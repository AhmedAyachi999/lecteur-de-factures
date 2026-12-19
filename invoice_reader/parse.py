"""Turn text copied from an invoice into numbers and dates. No guessing:
anything doubtful raises Unreadable."""
import re
from datetime import date
from decimal import Decimal

MONTHS = {
    "jan": 1, "fev": 2, "feb": 2, "mar": 3, "avr": 4, "apr": 4, "mai": 5, "may": 5,
    "juin": 6, "jun": 6, "juil": 7, "jul": 7, "aou": 8, "aug": 8, "sep": 9,
    "oct": 10, "nov": 11, "dec": 12,
}
# Currencies written with three decimals, where 700.000 means seven hundred.
THREE_DECIMALS = {"TND", "KWD", "BHD", "JOD", "LYD", "OMR", "IQD"}


class Unreadable(ValueError):
    pass


def parse_number(text, currency="TND"):
    """'1 618,494' -> 1618.494. With a three-decimal currency the last
    separator is always the decimal one."""
    if currency in THREE_DECIMALS and re.search(r"\d\s+\d{3}\s*$", text) and not re.search(r"[.,]", text):
        raise Unreadable(text)  # 1 999 000: the decimal comma was not read
    s = re.sub(r"(?i)tnd|dt|dinars?|eur|usd|[€$%\s\u00a0\u202f']", "", text)
    if not re.fullmatch(r"-?\d+([.,]\d+)*", s):
        raise Unreadable(text)
    seps = [c for c in s if c in ".,"]
    if not seps:
        return Decimal(s)
    head, tail = re.split(r"[.,](?=\d+$)", s)
    only_grouping = len(tail) == 3 and currency not in THREE_DECIMALS and (
        len(set(seps)) == 1)
    all_grouping = len(seps) > 1 and len(set(seps)) == 1 and currency not in THREE_DECIMALS
    if only_grouping or all_grouping:
        return Decimal(re.sub(r"[.,]", "", s))
    return Decimal(re.sub(r"[.,]", "", head) + "." + tail)


def parse_sum(text, currency="TND"):
    """'2,254 + 0,687' -> 2.941"""
    return sum((parse_number(p, currency) for p in text.split("+")), Decimal(0))


def decimals(text):
    m = re.search(r"[.,](\d+)\s*$", text.strip())
    return len(m.group(1)) if m else 0


def parse_date(text):
    """Day-first dates to YYYY-MM-DD."""
    t = text.strip().lower().replace("é", "e").replace("û", "u")
    m = re.search(r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", t)
    if m:
        y, mo, d = map(int, m.groups())
    elif m := re.search(r"\b(\d{1,2})\s*[/.\-]\s*(\d{1,2})\s*[/.\-]\s*(\d{4}|\d{2})\b", t):
        d, mo, y = map(int, m.groups())
    elif m := re.search(r"\b(\d{1,2})\s+([a-z]+)\.?\s+(\d{4})\b", t):
        d, y = int(m.group(1)), int(m.group(3))
        mo = next((n for k, n in MONTHS.items() if m.group(2).startswith(k)), 0)
    else:
        raise Unreadable(text)
    if y < 100:
        y += 2000
    try:
        return date(y, mo, d).isoformat()
    except ValueError:
        raise Unreadable(text)


def parse_currency(text):
    t = text.strip().lower()
    for code, words in {"TND": ("tnd", "dt", "dinar", "millime"), "EUR": ("eur", "€"),
                        "USD": ("usd", "$", "dollar")}.items():
        if any(w in t for w in words):
            return code
    if re.fullmatch(r"[a-z]{3}", t):
        return t.upper()
    raise Unreadable(text)
