"""Personal data masking and checks on every outgoing message."""

import logging
import re

from app.nlu import EMAIL, PHONE, PLACE, Understanding
from app.text import clean, fold

_INTRO = re.compile(
    r"\b(?:my name is|i am|i'm|this is|mera naam|naam hai|en peyar)\s+([A-Z][a-z]+(?: [A-Z][a-z]+)?)|"
    r"(?:मेरा नाम|என் பெயர்)\s+(\S+(?: \S+)?)")
_PINCODE = re.compile(r"(?<!\d)[1-9]\d{2} ?\d{3}(?!\d)")


def mask(text: str, *, name: str = "", spans: tuple[str, ...] = ()) -> tuple[str, list[str]]:
    """Replace personal data with fixed tokens. Returns the text and the tokens used."""
    out = clean(text)
    out = EMAIL.sub("[EMAIL]", out)
    out = PHONE.sub("[PHONE]", out)
    for span in sorted({s for s in spans if len(s) >= 2}, key=len, reverse=True):
        out = re.sub(re.escape(span), "[ADDRESS]", out, flags=re.I)
    out = _PINCODE.sub("[ADDRESS]", out)
    known = [name, *name.split()] if name else []
    for part in sorted({p for p in known if len(p) >= 3}, key=len, reverse=True):
        out = re.sub(rf"(?<!\w){re.escape(part)}(?!\w)", "[CUSTOMER_NAME]", out, flags=re.I)
    out = _INTRO.sub(lambda m: m[0].replace(m[1] or m[2], "[CUSTOMER_NAME]"), out)
    out = re.sub(r"(\[[A-Z_]+\])(?:[\s,]+\1)+", r"\1", out)
    return out, [t for t in ("[CUSTOMER_NAME]", "[PHONE]", "[ADDRESS]", "[EMAIL]") if t in out]


def safe_for_llm(masked: str, understanding: Understanding) -> bool:
    """Refuse when masking may have missed an address. The customer is asked instead."""
    if re.search(r"\d{4,}", masked):
        return False
    return not (PLACE.search(fold(masked)) and re.search(r"\d", masked))


# Outgoing messages

_PROMISE = re.compile(
    r"refund|discount|coupon|cash ?back|compensat|voucher|promo|\d+ ?% ?off|free (?:delivery|gift|of)|muft|"
    r"guarantee|definitely (?:arrive|deliver)|for sure|chhoot|"
    r"छूट|डिस्काउंट|रिफंड|कूपन|मुआवज|कैशबैक|मुफ्त|गारंटी|தள்ளுபடி|ரீஃபண்ட்|கூப்பன்|இழப்பீடு|இலவச|உத்தரவாத", re.I)
_NEGATED = re.compile(r"\b(?:can't|cannot|can not|unable|not|no|nahi|nahin)\b|नहीं|முடியாது|இல்லை", re.I)
_CONTRAST = re.compile(r"[.!?।\n]+|\b(?:but|lekin|however|instead)\b|लेकिन|ஆனால்", re.I)


def promises_something(text: str) -> bool:
    """True if a clause offers something nobody may promise. Declining is allowed."""
    return any(_PROMISE.search(c) and not _NEGATED.search(c) for c in _CONTRAST.split(clean(text)))


# Logs

class ScrubbingFilter(logging.Filter):
    """Last line of defence: the application should not log personal data at all."""

    def filter(self, record: logging.LogRecord) -> bool:
        message = record.getMessage()
        scrubbed = EMAIL.sub("[EMAIL]", PHONE.sub("[PHONE]", message))
        if scrubbed != message:
            record.msg, record.args = scrubbed, ()
        if record.exc_info:  # exception text can quote customer input
            kind = record.exc_info[0].__name__ if record.exc_info[0] else "error"
            record.msg, record.args = f"{record.getMessage()} [{kind}]", ()
            record.exc_info, record.exc_text = None, None
        return True


def install_log_scrubbing() -> None:
    for name in ("", "uvicorn", "uvicorn.error", "uvicorn.access"):
        for handler in logging.getLogger(name).handlers:
            if not any(isinstance(f, ScrubbingFilter) for f in handler.filters):
                handler.addFilter(ScrubbingFilter())
