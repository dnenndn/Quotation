"""Exact decimal amounts (3 places, as for Tunisian millimes). No floating point."""
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

STEP = Decimal("0.001")


def q3(value: Decimal) -> Decimal:
    return value.quantize(STEP, rounding=ROUND_HALF_UP)


def parse(value) -> Decimal | None:
    """Accept '1 503,000', '1503.000' or '1,503.00'. A lone comma is a decimal mark."""
    if value is None:
        return None
    text = "".join(str(value).split())
    if not text:
        return None
    if "," in text and "." in text:
        thousands = "," if text.rfind(".") > text.rfind(",") else "."
        text = text.replace(thousands, "")
    text = text.replace(",", ".")
    try:
        number = Decimal(text)
    except InvalidOperation:
        raise ValueError(f"'{value}' is not a number") from None
    if not number.is_finite() or abs(number) >= Decimal("1e12"):
        raise ValueError(f"'{value}' is not a usable number")
    return q3(number)


def text(value: Decimal | None) -> str | None:
    return None if value is None else f"{q3(value):f}"
