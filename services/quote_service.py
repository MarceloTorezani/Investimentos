from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Iterable

import requests
import streamlit as st
from dotenv import load_dotenv

load_dotenv()

BRAPI_BASE_URL = os.getenv("BRAPI_BASE_URL", "https://brapi.dev")
BRAPI_TIMEOUT = int(os.getenv("BRAPI_TIMEOUT", "10"))
BRAPI_TOKEN = os.getenv("BRAPI_API_KEY", "").strip()


@dataclass(frozen=True)
class Quote:
    symbol: str
    name: str
    currency: str
    price: Decimal
    change: Decimal | None
    change_percent: Decimal | None
    updated_at: datetime | None
    source: str = "brapi.dev"


def _decimal(value) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return None


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {BRAPI_TOKEN}"} if BRAPI_TOKEN else {}


def _request(path: str, params: dict[str, str]) -> dict:
    response = requests.get(
        f"{BRAPI_BASE_URL}{path}",
        params=params,
        headers=_headers(),
        timeout=BRAPI_TIMEOUT,
        verify=False
    )

    if response.status_code == 401:
        raise RuntimeError("Token da BRAPI ausente ou inválido.")
    if response.status_code == 403:
        raise RuntimeError("Seu plano BRAPI não permite este recurso.")
    if response.status_code == 429:
        retry_after = response.headers.get("Retry-After")
        suffix = f" Aguarde {retry_after}s." if retry_after else ""
        raise RuntimeError(f"Limite de requisições da BRAPI atingido.{suffix}")
    response.raise_for_status()
    return response.json()


def _parse_updated_at(value) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).replace(tzinfo=None)
    except ValueError:
        return None


@st.cache_data(ttl=60, show_spinner=False)
def get_b3_quotes(symbols: tuple[str, ...]) -> dict[str, Quote]:
    symbols = tuple(sorted({s.strip().upper() for s in symbols if s and s.strip()}))
    if not symbols:
        return {}

    data = _request("/api/v2/stocks/quote", {"symbols": ",".join(symbols)})
    quotes: dict[str, Quote] = {}
    for item in data.get("results", []):
        payload = item.get("data") or {}
        symbol = str(item.get("symbol") or item.get("requestedSymbol") or "").upper()
        price = _decimal(payload.get("regularMarketPrice"))
        if not symbol or price is None:
            continue
        quotes[symbol] = Quote(
            symbol=symbol,
            name=str(payload.get("shortName") or payload.get("longName") or symbol),
            currency=str(payload.get("currency") or "BRL").upper(),
            price=price,
            change=_decimal(payload.get("regularMarketChange")),
            change_percent=_decimal(payload.get("regularMarketChangePercent")),
            updated_at=_parse_updated_at(payload.get("regularMarketTime")),
        )
    return quotes


@st.cache_data(ttl=60, show_spinner=False)
def get_international_quotes(symbols: tuple[str, ...]) -> dict[str, Quote]:
    """Busca Stocks usando v2 e tenta o endpoint legado para símbolos internacionais.

    O endpoint legado da BRAPI documenta consultas por ticker e há exemplos
    públicos da própria brapi usando AAPL, enquanto a documentação geral
    recomenda v2 para novas integrações.
    """
    symbols = tuple(sorted({s.strip().upper() for s in symbols if s and s.strip()}))
    if not symbols:
        return {}

    try:
        quotes = get_b3_quotes(symbols)
    except Exception:
        quotes = {}

    missing = [s for s in symbols if s not in quotes]
    if missing:
        try:
            data = _request(f"/api/quote/{','.join(missing)}", {})
            for item in data.get("results", []):
                symbol = str(item.get("symbol") or "").upper()
                price = _decimal(item.get("regularMarketPrice"))
                if not symbol or price is None:
                    continue
                quotes[symbol] = Quote(
                    symbol=symbol,
                    name=str(item.get("shortName") or item.get("longName") or symbol),
                    currency=str(item.get("currency") or "USD").upper(),
                    price=price,
                    change=_decimal(item.get("regularMarketChange")),
                    change_percent=_decimal(item.get("regularMarketChangePercent")),
                    updated_at=_parse_updated_at(item.get("regularMarketTime")),
                )
        except Exception:
            # O chamador exibirá os ativos sem cotação como indisponíveis.
            pass
    return quotes


@st.cache_data(ttl=60, show_spinner=False)
def get_currency_usd_brl() -> Decimal:
    data = _request("/api/v2/currency", {"currency": "USD-BRL"})
    items = data.get("currency") or []
    if not items:
        raise RuntimeError("BRAPI não retornou USD/BRL.")
    bid = _decimal(items[0].get("bidPrice"))
    if bid is None or bid <= 0:
        raise RuntimeError("BRAPI retornou uma cotação USD/BRL inválida.")
    return bid


def get_current_quotes(positions: Iterable[dict]) -> tuple[dict[str, Quote], Decimal | None, list[str]]:
    positions = list(positions)
    br_symbols = tuple(
        p["codigo"] for p in positions
        if p.get("moeda") == "BRL"
    )
    usd_symbols = tuple(
        p["codigo"] for p in positions
        if p.get("moeda") == "USD"
    )

    errors: list[str] = []
    quotes: dict[str, Quote] = {}

    if br_symbols:
        try:
            quotes.update(get_b3_quotes(br_symbols))
        except Exception as exc:
            errors.append(f"Cotações BRL: {exc}")

    if usd_symbols:
        try:
            intl_quotes = get_international_quotes(usd_symbols)
            quotes.update(intl_quotes)
            missing = [s for s in usd_symbols if s not in intl_quotes]
            if missing:
                errors.append("Cotações internacionais não disponíveis para: " + ", ".join(missing))
        except Exception as exc:
            errors.append(f"Cotações internacionais: {exc}")

    usd_brl = None
    if usd_symbols:
        try:
            usd_brl = get_currency_usd_brl()
        except Exception as exc:
            errors.append(f"USD/BRL: {exc}")

    return quotes, usd_brl, errors


def clear_quote_cache() -> None:
    get_b3_quotes.clear()
    get_international_quotes.clear()
    get_currency_usd_brl.clear()
