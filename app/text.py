"""Text normalisation and word matching for English, Hindi, Hinglish and Tamil."""

import re
import unicodedata

INDIC = "\u0900-\u097F\u0B80-\u0BFF"
_LEFT = rf"(?<![\w{INDIC}])"
_RIGHT = rf"(?![\w{INDIC}])"
_TAMIL = re.compile(r"[\u0B80-\u0BFF]")
_DEVANAGARI = re.compile(r"[\u0900-\u0963\u0970-\u097F]")
_DIGITS = {ord(c): str(i % 10) for i, c in enumerate("०१२३४५६७८९௦௧௨௩௪௫௬௭௮௯")}
# Nukta and joiners vary between keyboards and do not change meaning here.
_IGNORED = {0x093C: None, 0x200B: None, 0x200C: None, 0x200D: None, 0xFEFF: None}

_NASAL = ("\u0901", "\u0902")


def clean(text: str) -> str:
    """Keep the customer's wording, with one encoding and ASCII digits."""
    text = unicodedata.normalize("NFKC", text).translate(_DIGITS).translate(_IGNORED)
    return re.sub(r"[ \t\r\f\v]+", " ", text).strip()


def fold(text: str) -> str:
    """Form used for matching only."""
    text = clean(text).lower().replace("’", "'").replace("`", "'").replace(*_NASAL)
    return re.sub(r"(.)\1{2,}", r"\1\1", text)


def words(*terms: str) -> re.Pattern:
    """Match whole words or phrases. Terms are regex fragments, already lower case.

    Tamil joins case endings to the noun, so Tamil terms may continue to the right.
    """
    parts = []  # written with or without chandrabindu, a word is the same
    for term in terms:
        term = unicodedata.normalize("NFKC", term).translate(_IGNORED).replace(*_NASAL)
        parts.append(f"(?:{term})" + ("" if _TAMIL.search(term) else _RIGHT))
    return re.compile(_LEFT + "(?:" + "|".join(parts) + ")")


def has_tamil(text: str) -> bool:
    return bool(_TAMIL.search(text))


def has_devanagari(text: str) -> bool:
    return bool(_DEVANAGARI.search(text))
