"""python3 -m issues validate | autofix on|off|status"""
import sys

from .runbook import Runbook
from .store import Store


def main(argv):
    cmd = argv[1] if len(argv) > 1 else ""
    if cmd == "validate":
        rb = Runbook().load()
        print(f"{len(rb.entries)} entries loaded: {', '.join(sorted(rb.entries))}")
        for e in rb.errors:
            print("ERROR", e)
        return 1 if rb.errors else 0
    if cmd == "autofix" and len(argv) > 2 and argv[2] in ("on", "off", "status"):
        s = Store()
        if argv[2] != "status":
            s.set("autofix", argv[2])
            s.event("autofix_switch", detail={"to": argv[2]})
        print(f"auto-fix is {s.get('autofix') or 'off'}")
        return 0
    print(__doc__)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
