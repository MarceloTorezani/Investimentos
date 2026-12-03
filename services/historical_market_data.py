"""Historical market data loaders for rebuilding monthly portfolio snapshots."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from zoneinfo import ZoneInfo

import requests


@dataclass(frozen=True)
class HistoricalPrice:
    date: date
    close: Decimal


@dataclass(frozen=True)
class HistoricalTreasuryPrice:
    date: date
    buy_rate: Decimal | None
    sell_rate: Decimal | None
    buy_price: Decimal | None
    sell_price: Decimal | None
    base_price: Decimal | None


def _decimal(value) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None
    return number if number.is_finite() else None


def _day(value, market: str = "B3") -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    try:
        # Brapi returns Unix seconds; convert into the exchange's local date.
        if isinstance(value, (int, float)) or str(value).isdigit():
            zone = "America/New_York" if market == "USA" else "America/Sao_Paulo"
            return datetime.fromtimestamp(float(value), ZoneInfo(zone)).date()
        return date.fromisoformat(str(value)[:10])
    except (ValueError, OverflowError, OSError):
        return None


class HistoricalMarketData:
    def __init__(self):
        self.brapi_url = os.getenv("BRAPI_BASE_URL", "https://brapi.dev").rstrip("/")
        self.brapi_token = os.getenv("BRAPI_API_KEY", "").strip()
        self.brapi_timeout = int(os.getenv("BRAPI_TIMEOUT", "15"))
        self.bq_url = os.getenv("BUSINESSQUANT_BASE_URL", "https://data.businessquant.com").rstrip("/")
        self.bq_key = os.getenv("BUSINESSQUANT_API_KEY", "").strip()
        self.bq_timeout = int(os.getenv("BUSINESSQUANT_TIMEOUT", "15"))

    def _brapi(self, path: str, params: dict) -> dict:
        response = requests.get(
            f"{self.brapi_url}{path}", params=params,
            headers={"Authorization": f"Bearer {self.brapi_token}"} if self.brapi_token else {},
            timeout=self.brapi_timeout,
        )
        if response.status_code >= 400:
            raise RuntimeError(f"BRAPI retornou HTTP {response.status_code} em {path}.")
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError("Resposta inválida da BRAPI.")
        return payload

    def _bq(self, params: dict) -> dict:
        if not self.bq_key:
            raise RuntimeError("BUSINESSQUANT_API_KEY não está configurada.")
        try:
            response = requests.get(
                f"{self.bq_url}/quotes", params={**params, "api_key": self.bq_key},
                timeout=self.bq_timeout,
            )
        except requests.RequestException:
            # Do not propagate requests' URL-bearing exception text because the
            # Business Quant credential is sent as a query parameter.
            raise RuntimeError("Falha de comunicação com a Business Quant.") from None
        if response.status_code >= 400:
            raise RuntimeError(f"Business Quant retornou HTTP {response.status_code} no histórico de preços.")
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError("Resposta inválida da Business Quant.")
        return payload

    def equity_prices(self, assets, start: date, end: date) -> tuple[dict[int, list[HistoricalPrice]], list[str]]:
        """Load raw closes; dividends are valued independently as cash flows."""
        output: dict[int, list[HistoricalPrice]] = {}
        errors: list[str] = []
        brapi_assets = [a for a in assets if a.tipo in {"ACAO", "BDR", "FII"}]
        bq_assets = [a for a in assets if a.tipo in {"STOCK", "ETF"}]

        def add(asset_id: int, points, market: str) -> None:
            parsed = []
            for point in points:
                day = _day(point.get("date"), market)
                close = _decimal(point.get("rawClose")) or _decimal(point.get("close"))
                if day is not None and close is not None and close > 0:
                    parsed.append(HistoricalPrice(day, close))
            if parsed:
                output[asset_id] = sorted(parsed, key=lambda p: p.date)

        # BRAPI accepts batches of up to 20 tickers on these history routes.
        for kind, path in (("FII", "/api/v2/fii/historical"), ("STOCKS", "/api/v2/stocks/historical")):
            selected = [a for a in brapi_assets if (a.tipo == "FII") == (kind == "FII")]
            for offset in range(0, len(selected), 20):
                batch = selected[offset:offset + 20]
                params = {
                    "symbols": ",".join(a.codigo for a in batch),
                    "startDate": start.isoformat(), "endDate": end.isoformat(),
                    "sortOrder": "asc",
                }
                if kind == "STOCKS":
                    params["includeRaw"] = "true"
                try:
                    try:
                        payload = self._brapi(path, params)
                    except RuntimeError as exc:
                        if kind != "STOCKS" or "HTTP 403" not in str(exc):
                            raise
                        # Keep historical reconstruction usable on plans that
                        # provide adjusted close but not rawClose fields.
                        params.pop("includeRaw", None)
                        payload = self._brapi(path, params)
                    rows = payload.get("fiis" if kind == "FII" else "results") or []
                    by_symbol = {}
                    for row in rows:
                        symbol = str(row.get("requestedSymbol") or row.get("symbol") or "").upper()
                        data = row.get("data") or row
                        by_symbol[symbol] = data.get("historicalDataPrice") or []
                    for asset in batch:
                        points = by_symbol.get(asset.codigo.upper(), [])
                        add(int(asset.id), points, "B3")
                        if not points:
                            errors.append(f"{asset.codigo}: a BRAPI não retornou preços históricos.")
                except Exception as exc:
                    errors.extend(f"{asset.codigo}: {exc}" for asset in batch)

        # BQ returns a keyed object for multi-ticker calls and paginates long ranges.
        for offset in range(0, len(bq_assets), 10):
            batch = bq_assets[offset:offset + 10]
            if not batch:
                continue
            per_symbol: dict[str, list] = {a.codigo.upper(): [] for a in batch}
            try:
                page = 1
                total_pages = 1
                while page <= total_pages and page <= 100:
                    payload = self._bq({
                        "ticker": ",".join(per_symbol), "mode": "eod",
                        "from_date": start.isoformat(), "till_date": end.isoformat(),
                        "page": page, "limit": 10000,
                    })
                    # BQ returns a direct {metadata, data} object for one
                    # ticker, but a {TICKER: {metadata, data}} map for batches.
                    direct_data = payload.get("data")
                    if isinstance(direct_data, list):
                        metadata = payload.get("metadata") or {}
                        symbol = str(metadata.get("ticker") or payload.get("ticker") or "").upper()
                        if not symbol and len(batch) == 1:
                            symbol = batch[0].codigo.upper()
                        if symbol in per_symbol:
                            per_symbol[symbol].extend(direct_data)
                        pagination = metadata.get("pagination") or {}
                        total_pages = max(total_pages, int(pagination.get("total_pages") or 1))
                    else:
                        for symbol, block in payload.items():
                            if not isinstance(block, dict) or not isinstance(block.get("data"), list):
                                continue
                            ticker = str(symbol).upper()
                            per_symbol.setdefault(ticker, []).extend(block["data"])
                            pagination = (block.get("metadata") or {}).get("pagination") or {}
                            total_pages = max(total_pages, int(pagination.get("total_pages") or 1))
                    page += 1
                for asset in batch:
                    points = per_symbol.get(asset.codigo.upper(), [])
                    add(int(asset.id), points, "USA")
                    if not points:
                        errors.append(f"{asset.codigo}: a Business Quant não retornou preços históricos.")
            except Exception as exc:
                errors.extend(f"{asset.codigo}: {exc}" for asset in batch)
        return output, errors

    def usd_brl(self, start: date, end: date) -> tuple[list[tuple[date, Decimal]], list[str]]:
        try:
            payload = self._brapi("/api/v2/currency/historical", {
                "currency": "USD-BRL", "startDate": start.isoformat(),
                "endDate": end.isoformat(), "sortOrder": "asc", "limit": 50000,
            })
            observations = []
            for result in payload.get("results") or []:
                for item in result.get("observations") or []:
                    day = _day(item.get("date"))
                    value = _decimal(item.get("value"))
                    if day is not None and value is not None and value > 0:
                        observations.append((day, value))
            return sorted(observations), []
        except Exception as exc:
            return [], [f"Câmbio histórico USD/BRL: {exc}"]

    def treasury_prices(self, symbols: set[str], start: date, end: date) -> tuple[dict[str, list[HistoricalTreasuryPrice]], list[str]]:
        output: dict[str, list[HistoricalTreasuryPrice]] = {}
        errors = []
        ordered = sorted(symbol for symbol in symbols if symbol)
        for offset in range(0, len(ordered), 20):
            batch = ordered[offset:offset + 20]
            try:
                payload = self._brapi("/api/v2/treasury/indicators/history", {
                    "symbols": ",".join(batch), "startDate": start.isoformat(),
                    "endDate": end.isoformat(), "sortOrder": "asc",
                })
                for row in payload.get("results") or []:
                    symbol = str(row.get("symbol") or "")
                    points = []
                    for point in row.get("history") or []:
                        day = _day(point.get("baseDate"))
                        if day is None:
                            continue
                        points.append(HistoricalTreasuryPrice(
                            day, _decimal(point.get("buyRate")), _decimal(point.get("sellRate")),
                            _decimal(point.get("buyPrice")), _decimal(point.get("sellPrice")),
                            _decimal(point.get("basePrice")),
                        ))
                    if points:
                        output[symbol] = sorted(points, key=lambda p: p.date)
                for symbol in batch:
                    if symbol not in output:
                        errors.append(f"{symbol}: a BRAPI não retornou histórico do Tesouro Direto.")
            except Exception as exc:
                errors.extend(f"{symbol}: {exc}" for symbol in batch)
        return output, errors
