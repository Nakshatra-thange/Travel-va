"""Deterministic script-preserving transcript normalization."""

import re
import unicodedata
from dataclasses import dataclass

from .travel import TERMS

CODES = {term.code for term in TERMS if term.code}
NUMBER_GROUPS = re.compile(r"(?<![\d,])(?:\d{1,3}(?:,\d{3})+|\d{1,2}(?:,\d{2})+,\d{3})(?![\d,])")
WORD = re.compile(r"(?<!\w)[a-z]{2,5}(?!\w)", re.IGNORECASE | re.ASCII)


@dataclass(frozen=True, slots=True)
class Normalization:
    casefold: bool = True
    strip_punctuation: bool = True


def normalize(text, options=Normalization()):
    value = unicodedata.normalize("NFKC", text)
    if options.casefold:
        value = value.casefold()
    value = "".join(str(unicodedata.decimal(char)) if char.isdecimal() else char for char in value)
    value = value.replace("−", "-")
    value = NUMBER_GROUPS.sub(lambda m: m[0].replace(",", ""), value)
    if options.strip_punctuation:
        result = []
        for i, char in enumerate(value):
            left = i > 0 and value[i - 1].isdecimal()
            right = i + 1 < len(value) and value[i + 1].isdecimal()
            number_separator = char in ".,/:-" and left and right
            sign = char in "-+" and right and (i == 0 or not value[i - 1].isalnum())
            result.append(" " if unicodedata.category(char).startswith("P") and not (number_separator or sign)
                          else char)
        value = "".join(result)
    value = WORD.sub(lambda m: m[0].upper() if m[0].upper() in CODES else m[0], value)
    return " ".join(value.split())
