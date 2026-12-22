"""Secret and PII redaction. Applied to every report before it is stored."""
import re

PATTERNS = [
    (re.compile(r"\b\d{8,10}:[A-Za-z0-9_-]{30,}\b"), "[REDACTED-BOT-TOKEN]"),
    (re.compile(r"\bsk-[A-Za-z0-9_-]{6,}"), "sk-[REDACTED]"),
    (re.compile(r"\b(gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})"), "[REDACTED-GH]"),
    (re.compile(r"\b(xox[abpr]-[A-Za-z0-9-]{10,})"), "[REDACTED-SLACK]"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "[REDACTED-AWS]"),
    (re.compile(r"(?i)\b(bearer)\s+[A-Za-z0-9._~+/=-]{12,}"), r"\1 [REDACTED]"),
    (re.compile(r"(?i)\b(authorization|x-api-key|api[_-]?key|token|secret|password|passwd|pwd)(\"?\s*[:=]\s*\"?)[^\s\"',;&]{4,}"),
     r"\1\2[REDACTED]"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{5,}"), "[REDACTED-JWT]"),
    (re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"), "[REDACTED-EMAIL]"),
    (re.compile(r"(?<![\w.])\+?1?[\s.(-]{0,2}\d{3}[\s.)-]{0,2}\d{3}[\s.-]\d{4}(?![\w.])"), "[REDACTED-PHONE]"),
]


def redact(text):
    if text is None:
        return None
    s = str(text)
    for rx, rep in PATTERNS:
        s = rx.sub(rep, s)
    return s


def redact_obj(o):
    if isinstance(o, str):
        return redact(o)
    if isinstance(o, list):
        return [redact_obj(x) for x in o]
    if isinstance(o, dict):
        return {k: redact_obj(v) for k, v in o.items()}
    return o
