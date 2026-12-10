from decimal import ROUND_HALF_UP, Decimal

ONE_MILLION = Decimal(1_000_000)
# 10 decimal places is enough for a single token of the cheapest model
COST_QUANT = Decimal("0.0000000001")


def to_decimal(value) -> Decimal:
    """Convert prices from config/JSON without going through float."""
    if isinstance(value, Decimal):
        return value
    if isinstance(value, float):
        # YAML/JSON numbers can come in as float, str() keeps what was written
        return Decimal(str(value))
    return Decimal(value)


def calculate_cost(
    input_tokens: int,
    output_tokens: int,
    input_price_per_1m: Decimal,
    output_price_per_1m: Decimal,
) -> Decimal:
    if input_tokens < 0 or output_tokens < 0:
        raise ValueError("token counts can't be negative")
    total = (
        Decimal(input_tokens) * input_price_per_1m + Decimal(output_tokens) * output_price_per_1m
    ) / ONE_MILLION
    return total.quantize(COST_QUANT, rounding=ROUND_HALF_UP)
