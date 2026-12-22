"""The hold re-raise: an item on HOLD is sent again every 72 h with live buttons until someone decides."""
import json
import unittest

from helpers import Base, unk
from issues import engine, notify, templates


class TestHoldReraise(Base):
    def expire(self, source):
        _, r = self.post(unk(source=source))
        iid = r["incident_id"]
        self.advance(hours=12, minutes=1)
        self.tick()
        return iid

    def test_expired_hold_keeps_live_buttons_and_takes_approve(self):
        iid = self.expire("check:hold-buttons")
        inc = self.s.incident(iid)
        self.assertEqual((inc["state"], inc["decision"], inc["decision_by"]), ("open", "HOLD", "expired"))
        self.assertEqual(notify.buttons(inc), ["APPROVE", "DENY", "HOLD"])
        self.assertIn("Buttons still work", templates.decision_line(inc))
        ok, msg = engine.record_decision(self.s, iid, "APPROVE", "op", nonce=inc["nonce"])
        self.assertTrue(ok)
        inc = self.s.incident(iid)
        self.assertEqual((inc["decision"], inc["decision_by"]), ("APPROVE", "op"))
        self.assertEqual(notify.buttons(inc), [])
        self.assertIn("Already decided", engine.record_decision(self.s, iid, "APPROVE", "op", nonce=inc["nonce"])[1])
        self.assertEqual(self.ev("decision", iid)[-1]["was"], "HOLD")

    def test_hold_repings_every_72h_until_decided(self):
        iid = self.expire("check:hold-reping")
        count = lambda: self.kinds(iid).count("hold_reping")  # noqa: E731
        self.assertEqual(count(), 0)
        self.advance(hours=71)
        self.tick()
        self.assertEqual(count(), 0)                                        # not before 72 h
        self.advance(hours=2)
        self.tick()
        self.assertEqual(count(), 1)
        self.tick()
        self.assertEqual(count(), 1)                                        # once per 72 h, not once per tick
        row = self.outbox("hold_reping")[0]
        kind, text, btns = notify.render(self.s, self.rb, row)
        self.assertEqual(kind, "send")
        self.assertIn(f"HOLD REMINDER #{iid}", text)
        self.assertEqual(btns, ["APPROVE", "DENY", "HOLD"])
        self.advance(hours=72)
        self.tick()
        self.assertEqual(count(), 2)                                        # 72 h after the last reminder
        self.advance(hours=1)
        ok, msg = engine.record_decision(self.s, iid, "HOLD", "op", nonce=self.s.incident(iid)["nonce"])
        self.assertTrue(ok)                                                 # pressing HOLD again snoozes
        self.assertIn("Reminder every 72 h", msg)
        self.advance(hours=71)
        self.tick()
        self.assertEqual(count(), 2)                                        # the clock restarted at the press
        self.advance(hours=2)
        self.tick()
        self.assertEqual(count(), 3)
        self.assertTrue(engine.record_decision(self.s, iid, "DENY", "op")[0])
        self.advance(hours=500)
        self.tick()
        self.assertEqual(count(), 3)                                        # decided: no more reminders
        self.assertEqual(notify.render(self.s, self.rb, row)[0], "drop")    # a queued reminder for a decided item drops

    def test_resolved_item_gets_no_reminder(self):
        iid = self.expire("check:hold-resolved")
        self.post(unk(source="check:hold-resolved", status="recovered"))
        self.advance(hours=100)
        self.tick()
        self.assertNotIn("hold_reping", self.kinds(iid))

    def test_known_gap_a_dropped_reminder_still_restarts_the_clock(self):
        """Documents a known limit (README): the clock starts at enqueue, not delivery."""
        iid = self.expire("check:hold-gap")
        self.advance(hours=73)
        self.tick()
        self.s.db.execute("UPDATE outbox SET state='dropped' WHERE role='hold_reping'")
        self.advance(hours=1)
        self.tick()
        self.assertEqual(self.kinds(iid).count("hold_reping"), 1)          # nothing re-queued for another 71 h

    def test_reminder_text_has_no_emoji_and_is_plain(self):
        iid = self.expire("check:hold-text")
        self.advance(hours=73)
        self.tick()
        self.notifier.deliver(self.s, self.rb)
        out = "\n".join(self.sent)
        self.assertIn("HOLD REMINDER", out)
        self.assertTrue(all(ord(c) < 0x2600 or c in "·" for c in out))
        self.assertEqual(json.loads(self.outbox("hold_reping")[0]["payload_json"]), {"render": "hold_reping"})


if __name__ == "__main__":
    unittest.main()
