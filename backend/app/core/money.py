"""Money helpers. All money is stored as integer minor units (cents). Never floats."""
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

GST_RATE_DENOMINATOR = 11  # GST-inclusive price: GST = price / 11 (10% GST in Australia)


class MoneyParseError(ValueError):
    pass


def parse_money_to_cents(value: object, *, unit: str = "dollars") -> int | None:
    """Parse a money value from a POS export to integer cents.

    Accepts '12.50', '$12.50', '1,234.50', '-3', '(3.00)'. Returns None for blank values.
    Rejects values with more precision than one cent rather than silently rounding.
    """
    if value is None:
        return None
    if isinstance(value, bool):
        raise MoneyParseError("boolean is not a money value")
    if isinstance(value, int):
        return value if unit == "cents" else value * 100
    if isinstance(value, float):
        raise MoneyParseError("floating point money values are not accepted; pass strings")
    s = str(value).strip()
    if s == "":
        return None
    negative = False
    if s.startswith("(") and s.endswith(")"):
        negative, s = True, s[1:-1]
    s = s.replace("AUD", "").replace("A$", "").replace("$", "").replace(",", "").replace(" ", "")
    if s.startswith("-"):
        negative, s = (not negative), s[1:]
    try:
        d = Decimal(s)
    except InvalidOperation as exc:
        raise MoneyParseError(f"not a money value: {value!r}") from exc
    if unit == "cents":
        if d != d.to_integral_value():
            raise MoneyParseError(f"fractional cents not allowed: {value!r}")
        cents = int(d)
    else:
        q = d * 100
        if q != q.to_integral_value():
            raise MoneyParseError(f"more than 2 decimal places: {value!r}")
        cents = int(q)
    return -cents if negative else cents


def gst_from_inclusive_cents(gross_cents: int) -> int:
    """GST component of a GST-inclusive amount (1/11th), rounded half-up to the cent."""
    d = (Decimal(gross_cents) / Decimal(GST_RATE_DENOMINATOR)).quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    return int(d)


def format_aud(cents: int | None) -> str:
    if cents is None:
        return "—"
    sign = "-" if cents < 0 else ""
    c = abs(cents)
    return f"{sign}${c // 100:,}.{c % 100:02d}"
