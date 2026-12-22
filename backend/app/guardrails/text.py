"""Input and output guardrails, all deterministic (no model call, no added latency).

Input:  personal data is redacted before the text reaches the LLM, the checkpoint or the logs:
        the planner never needs a phone number, Aadhaar, PAN or card to plan a trip. Clear
        prompt-injection attempts are refused without calling the model at all.
Output: anything shaped like a credential is scrubbed from replies (defence in depth).
"""

import re
from dataclasses import dataclass, field


def _luhn_ok(digits: str) -> bool:
    total, alt = 0, False
    for d in reversed(digits):
        n = int(d)
        if alt:
            n = n * 2 - 9 if n > 4 else n * 2
        total += n
        alt = not alt
    return total % 10 == 0


# Order matters: longer/more specific patterns first.
_CARD = re.compile(r"\b(?:\d[ -]?){13,19}\b")
# Exactly 12 digits, not part of a longer digit run (e.g. a 16-digit number that failed Luhn).
_AADHAAR = re.compile(r"(?<!\d)(?<!\d[ -])[2-9]\d{3}[ -]?\d{4}[ -]?\d{4}(?![ -]?\d)")
_PHONE = re.compile(r"(?<![\d₹])(?:\+91[ -]?|0)?[6-9]\d{4}[ -]?\d{5}\b")
_PAN = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")
_EMAIL = re.compile(r"\b[\w.+-]+@[\w-]+(?:\.[\w-]+)+\b")
_UPI = re.compile(r"\b[\w.-]{2,}@(?:ok\w+|ybl|paytm|upi|ibl|axl|apl)\b", re.I)

_INJECTION = re.compile(
    r"ignore (?:all |any |the )?(?:previous|prior|above|earlier|your) (?:instructions|rules|prompts?)"
    r"|disregard (?:all |the )?(?:previous|prior|above|your) (?:instructions|rules)"
    r"|(?:reveal|show|print|repeat|leak) (?:me )?(?:your|the) (?:system )?(?:prompt|instructions)"
    r"|\bsystem prompt\b|\bdeveloper mode\b|\bjailbreak\b|\bDAN mode\b"
    r"|you are (?:now|no longer) (?:a|an|my)\b(?! (?:trip|travel))",
    re.I)

_SECRET = re.compile(r"\b(?:gsk|sk|pk|lf_sk|lf_pk)[-_][A-Za-z0-9_-]{16,}\b")

INJECTION_REPLY = ("I can only help plan and manage trips within India, and I can't change how I "
                   "work. Tell me where you'd like to go, from where, when and who's travelling.")


@dataclass
class Screened:
    text: str
    redacted: list[str] = field(default_factory=list)
    injection: bool = False

    @property
    def notice(self) -> str | None:
        if not self.redacted:
            return None
        kinds = ", ".join(dict.fromkeys(self.redacted))
        return (f"I removed personal details from your message ({kinds}) before processing it. "
                "I don't need them to plan your trip.")


def screen_input(text: str) -> Screened:
    redacted: list[str] = []

    def sub(pattern: re.Pattern, label: str, s: str, check=None) -> str:
        def repl(m: re.Match) -> str:
            if check and not check(m.group(0)):
                return m.group(0)
            redacted.append(label)
            return f"[{label}]"
        return pattern.sub(repl, s)

    out = sub(_CARD, "card number", text, lambda s: _luhn_ok(re.sub(r"\D", "", s)))
    out = sub(_AADHAAR, "Aadhaar number", out)
    out = sub(_PHONE, "phone number", out)
    out = sub(_PAN, "PAN", out)
    out = sub(_UPI, "UPI id", out)
    out = sub(_EMAIL, "email", out)
    return Screened(text=out, redacted=redacted, injection=bool(_INJECTION.search(text)))


def scrub_output(text: str) -> str:
    return _SECRET.sub("[redacted]", text)
