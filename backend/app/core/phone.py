"""Malagasy mobile numbers, normalised to E.164 (+261 3X XX XXX XX).

One account per phone number (§10): every number is stored in this single
form, so "034 12 345 67", "0341234567" and "+261 34 12 345 67" are the same.
"""

import re

_MOBILE = re.compile(r"^3[2-9]\d{7}$")  # operator prefix 32-39, then 7 digits


class InvalidPhoneError(ValueError):
    pass


def normalize_phone(raw: str) -> str:
    digits = re.sub(r"[\s.\-()]", "", raw)
    if digits.startswith("+261"):
        national = digits[4:]
    elif digits.startswith("00261"):
        national = digits[5:]
    elif digits.startswith("261") and len(digits) == 12:
        national = digits[3:]
    elif digits.startswith("0"):
        national = digits[1:]
    else:
        national = digits
    if not _MOBILE.fullmatch(national):
        raise InvalidPhoneError("numéro de mobile malgache invalide")
    return f"+261{national}"


def mask_phone(phone: str) -> str:
    """+261341234567 -> +261 34 ** *** 67, for logs."""
    return f"{phone[:4]} {phone[4:6]} ** *** {phone[-2:]}"
