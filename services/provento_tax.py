"""Tax assumptions requested for imported and manually registered distributions."""
from datetime import date, timedelta
from decimal import Decimal, ROUND_HALF_UP

ZERO = Decimal("0")
TWO_PLACES = Decimal("0.00000001")
JCP_RATE_BEFORE_2026 = Decimal("0.15")
JCP_RATE_FROM_2026 = Decimal("0.175")
INTERNATIONAL_RATE = Decimal("0.30")
JCP_CHANGE_DATE = date(2026, 1, 1)


def _exchange_sessions(day: date, market: str) -> set[date]:
    import pandas_market_calendars as calendars

    name = "NYSE" if str(market).upper() in {"USA", "US", "USD", "NYSE"} else "BMF"
    calendar = calendars.get_calendar(name)
    schedule = calendar.schedule(
        start_date=(day - timedelta(days=20)).isoformat(),
        end_date=(day + timedelta(days=20)).isoformat(),
    )
    return {session.date() for session in schedule.index}


def _shift_business_day(day: date, direction: int, market: str) -> date:
    try:
        sessions = _exchange_sessions(day, market)
        candidate = day
        while True:
            candidate += timedelta(days=direction)
            if candidate in sessions:
                return candidate
    except Exception:
        # Keep date entry usable if an old package lacks a historical session.
        candidate = day + timedelta(days=direction)
        while candidate.weekday() >= 5:
            candidate += timedelta(days=direction)
        return candidate


def previous_business_day(day: date, market: str = "B3") -> date:
    """Return the previous session in the B3 or NYSE calendar."""
    return _shift_business_day(day, -1, market)


def next_business_day(day: date, market: str = "B3") -> date:
    """Return the next session in the B3 or NYSE calendar."""
    return _shift_business_day(day, 1, market)


def resolve_provento_dates(
    data_com: date | None, data_ex: date | None, market: str = "B3"
) -> tuple[date | None, date | None]:
    """Infer a missing COM from EX, or a missing EX from COM."""
    if data_com is None and data_ex is not None:
        data_com = previous_business_day(data_ex, market)
    elif data_ex is None and data_com is not None:
        data_ex = next_business_day(data_com, market)
    return data_com, data_ex


def prescribed_tax_rate(asset_type: str, provento_type: str, data_com: date | None) -> Decimal | None:
    """Return the configured rate, or None when the given rules do not determine it."""
    asset_type = (asset_type or "").upper()
    provento_type = (provento_type or "").upper()
    if asset_type in {"FII", "BDR"}:
        return ZERO
    if asset_type in {"STOCK", "ETF"}:
        return INTERNATIONAL_RATE
    if asset_type == "ACAO":
        if provento_type == "JCP":
            if data_com is None:
                return None
            return JCP_RATE_BEFORE_2026 if data_com < JCP_CHANGE_DATE else JCP_RATE_FROM_2026
        if provento_type == "DIVIDENDO":
            return ZERO
    return None


def calculate_tax(gross: Decimal, rate: Decimal) -> Decimal:
    return (gross * rate).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)
