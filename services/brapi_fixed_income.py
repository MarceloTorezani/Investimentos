"""BRAPI market data and manual IPCA projections for fixed-income calculations.

BRAPI observations and Treasury quotes stay in process memory. Monthly IPCA
projections entered by administrators are read from the global application table.
"""

from __future__ import annotations

import os
import time
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

import requests

ZERO = Decimal("0")
_CACHE_TTL_SECONDS = 900
_CACHE: dict[tuple, tuple[float, object]] = {}


def clear_fixed_income_api_cache() -> None:
    """Force the next macro or Treasury query to read fresh BRAPI data."""
    _CACHE.clear()


@dataclass(frozen=True)
class MacroObservation:
    date: date
    value: Decimal
    estimated: bool = False
    source: str = "BRAPI"


@dataclass(frozen=True)
class TreasuryQuote:
    symbol: str
    titulo: str
    bond_type: str
    indexer: str
    coupon_type: str
    maturity_date: date | None
    base_date: date | None
    buy_rate: Decimal | None
    sell_rate: Decimal | None
    buy_price: Decimal | None
    sell_price: Decimal | None
    base_price: Decimal | None


def _base_url() -> str:
    return os.getenv("BRAPI_BASE_URL", "https://brapi.dev").rstrip("/")


def _headers() -> dict[str, str]:
    token = os.getenv("BRAPI_API_KEY", "").strip()
    return {"Authorization": f"Bearer {token}"} if token else {}


def _request(path: str, *, params: dict, timeout: int | None = None) -> dict:
    response = requests.get(
        f"{_base_url()}{path}", params=params, headers=_headers(),
        timeout=timeout or int(os.getenv("BRAPI_TIMEOUT", "15")),
        verify=False
    )
    response.raise_for_status()
    payload = response.json()
    if not isinstance(payload, dict):
        raise ValueError("Resposta inesperada da BRAPI.")
    return payload


def _cached(key: tuple, loader):
    now = time.monotonic()
    entry = _CACHE.get(key)
    if entry and entry[0] > now:
        return entry[1]
    value = loader()
    if len(_CACHE) >= 64:
        expired = [cache_key for cache_key, (expires, _) in _CACHE.items() if expires <= now]
        for cache_key in expired:
            _CACHE.pop(cache_key, None)
        if len(_CACHE) >= 64:
            _CACHE.pop(next(iter(_CACHE)))
    _CACHE[key] = (now + _CACHE_TTL_SECONDS, value)
    return value


def _decimal(value) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        parsed = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return parsed if parsed.is_finite() else None


def _date(value) -> date | None:
    if not value:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value)[:10])
    except ValueError:
        return None


def fetch_macro_series(symbols: set[str] | list[str] | tuple[str, ...], start: date, end: date) -> dict[str, list[MacroObservation]]:
    """Fetch BRAPI history and fill missing IPCA months with global manual projections."""
    normalized = tuple(sorted({str(symbol).lower() for symbol in symbols if symbol}))
    if not normalized or end < start:
        return {}
    key = ("macro", normalized, start.isoformat(), end.isoformat(), _base_url())

    def load():
        series: dict[str, list[MacroObservation]] = {}
        try:
            payload = _request("/api/v2/macro", params={
                "symbols": ",".join(normalized),
                "startDate": start.isoformat(), "endDate": end.isoformat(),
                "sortOrder": "asc", "limit": "50000",
            })
            results = payload.get("results")
            if not isinstance(results, list):
                raise ValueError("A BRAPI não retornou a série histórica macroeconômica.")
            for result in results:
                metadata = result.get("series") or {}
                slug = str(metadata.get("slug") or "").lower()
                observations = result.get("observations") or []
                parsed = []
                for observation in observations:
                    point_date = _date(observation.get("date"))
                    value = _decimal(observation.get("value"))
                    if point_date is not None and value is not None:
                        parsed.append(MacroObservation(point_date, value))
                series[slug] = sorted(parsed, key=lambda point: point.date)
        except Exception:
            if "ipca" not in normalized:
                raise
        if "ipca" in normalized:
            # Manual values are provisional only. A realized BRAPI value for
            # the same month always takes precedence.
            actual_by_month = {point.date.replace(day=1): point for point in series.get("ipca", [])}
            from services.ipca_projection_service import list_ipca_projections

            projections = list_ipca_projections(start, end)
            for projection in projections:
                point = MacroObservation(
                    projection.competencia,
                    Decimal(str(projection.percentual)),
                    estimated=True,
                    source="MANUAL",
                )
                actual_by_month.setdefault(point.date.replace(day=1), point)
            series["ipca"] = sorted(actual_by_month.values(), key=lambda point: point.date)
        return series

    return _cached(key, load)


def _title_for(row: dict) -> str:
    bond_type = str(row.get("bondType") or row.get("symbol") or "Tesouro Direto").strip()
    maturity = _date(row.get("maturityDate"))
    return f"{bond_type} {maturity:%d/%m/%Y}" if maturity else bond_type


def _parse_treasury_row(row: dict) -> TreasuryQuote | None:
    symbol = str(row.get("symbol") or "").strip()
    if not symbol:
        return None
    return TreasuryQuote(
        symbol=symbol,
        titulo=_title_for(row),
        bond_type=str(row.get("bondType") or "Tesouro Direto"),
        indexer=str(row.get("indexer") or "").lower(),
        coupon_type=str(row.get("couponType") or "").lower(),
        maturity_date=_date(row.get("maturityDate")),
        base_date=_date(row.get("baseDate")),
        buy_rate=_decimal(row.get("buyRate")),
        sell_rate=_decimal(row.get("sellRate")),
        buy_price=_decimal(row.get("buyPrice")),
        sell_price=_decimal(row.get("sellPrice")),
        base_price=_decimal(row.get("basePrice")),
    )


def list_treasury_quotes() -> list[TreasuryQuote]:
    """Return the latest BRAPI Treasury catalog and prices, in memory only."""
    key = ("treasury-list", _base_url())

    def load():
        quotes: dict[str, TreasuryQuote] = {}
        page = 1
        while page <= 100:
            payload = _request("/api/v2/treasury/list", params={"page": page, "limit": 100})
            rows = payload.get("results")
            if not isinstance(rows, list):
                raise ValueError("A BRAPI não retornou o catálogo do Tesouro Direto.")
            for row in rows:
                quote = _parse_treasury_row(row)
                if quote is not None:
                    quotes[quote.symbol] = quote
            pagination = payload.get("pagination") or {}
            has_next = pagination.get("hasNextPage")
            total_pages = pagination.get("totalPages")
            if has_next is False or not rows:
                break
            if has_next is not True and total_pages is not None and int(total_pages) > 0 and page >= int(total_pages):
                break
            if has_next is None and total_pages is None and len(rows) < 100:
                break
            page += 1
        return sorted(quotes.values(), key=lambda quote: (quote.maturity_date or date.max, quote.titulo))

    return _cached(key, load)
