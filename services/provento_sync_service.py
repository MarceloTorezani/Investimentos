from __future__ import annotations

import hashlib
import logging
import os
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation
from functools import lru_cache

import requests
from sqlalchemy import func, or_, select

from config.database import get_session
from database.investment_models import Ativo, Operacao
from database.corporate_action_models import CorporateAction
from database.proventos_models import Provento
from database.sync_models import ProventoSyncAudit, ProventoSyncLog
from services.provento_tax import calculate_tax, prescribed_tax_rate, resolve_provento_dates
from services.cash_service import rebuild_cash_ledger
from services.corporate_action_math import quantity_after_history

logger = logging.getLogger(__name__)
ZERO = Decimal("0")
MIN_DAILY_SYNC_WINDOW_DAYS = 731


def _d(value) -> Decimal:
    if value is None:
        return ZERO
    try:
        return Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        return ZERO


def _date_from_value(value) -> date | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    text = str(value).strip()
    # API timestamps are ISO-like; date portion is stable across timezone suffix variants.
    try:
        return date.fromisoformat(text[:10])
    except ValueError:
        pass
    for fmt in ("%d/%m/%Y",):
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            pass
    return None


def _previous_business_day(day: date, market: str = "B3") -> date:
    from services.provento_tax import previous_business_day
    return previous_business_day(day, market)


def _event_key(source: str, usuario_id: int, symbol: str, event_type: str,
               reference_date: date | None, *, data_com: date | None = None,
               data_ex: date | None = None, payment_date: date | None = None,
               rate: Decimal | None = None, provider_id: str | None = None) -> str:
    # Keep the legacy form available for callers that only know one reference date.
    # Provider events are keyed by the complete payment identity so two distributions
    # for the same ticker/COM date remain distinct when their dates or per-share rates differ.
    if data_com is None and data_ex is None and payment_date is None and rate is None and provider_id is None:
        identity = reference_date.isoformat() if reference_date else ""
    elif provider_id is not None:
        identity = f"PROVIDER_ID|{provider_id}"
    else:
        normalized_rate = format(rate.normalize(), "f") if rate is not None else ""
        identity = "|".join((
            data_com.isoformat() if data_com else "",
            data_ex.isoformat() if data_ex else "",
            payment_date.isoformat() if payment_date else "",
            normalized_rate,
            provider_id or "",
        ))
    raw = f"{source}|{usuario_id}|{symbol.upper()}|{event_type.upper()}|{identity}"
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _provider_event_id(event: dict) -> str | None:
    for field in ("id", "eventId", "dividendId", "paymentId"):
        value = event.get(field)
        if value not in (None, ""):
            return str(value).strip()
    return None


@dataclass
class SyncStats:
    ativos_consultados: int = 0
    eventos_consultados: int = 0
    proventos_criados: int = 0
    proventos_atualizados: int = 0
    manuais_conciliados: int = 0
    legados_conciliados: int = 0
    eventos_ignorados: int = 0
    erros: int = 0


class BrapiProventoProvider:
    def __init__(self, base_url: str, token: str, timeout: int = 15):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout

    def _get(self, path: str, params: dict[str, str]) -> dict:
        headers = {"Authorization": f"Bearer {self.token}"} if self.token else {}
        response = requests.get(f"{self.base_url}{path}", params=params, headers=headers, timeout=self.timeout)
        response.raise_for_status()
        return response.json()

    def _dividends(self, path: str, symbol: str, start_date: date, end_date: date) -> list[dict]:
        payload = self._get(path, {
            "symbols": symbol,
            "startDate": start_date.isoformat(),
            "endDate": end_date.isoformat(),
            "sortOrder": "asc",
            "includeRaw": "true",
        })
        # v2 dividend endpoints return `dividends`; tolerate wrapped quote responses too.
        events = payload.get("dividends")
        if events is None:
            results = payload.get("results") or []
            events = []
            for result in results:
                data = result.get("data") or result
                events.extend(data.get("cashDividends") or [])
                dividends_data = data.get("dividendsData") or {}
                events.extend(dividends_data.get("cashDividends") or [])
        return events or []

    def stocks_dividends(self, symbol: str, start_date: date, end_date: date) -> list[dict]:
        return self._dividends("/api/v2/stocks/dividends", symbol, start_date, end_date)

    def fii_dividends(self, symbol: str, start_date: date, end_date: date) -> list[dict]:
        return self._dividends("/api/v2/fii/dividends", symbol, start_date, end_date)

    @staticmethod
    def historical_usd_brl(day: date, base_url: str, token: str, timeout: int) -> Decimal | None:
        # Future payment dates do not have an observed exchange rate yet.
        if day > date.today():
            return None
        observations = BrapiProventoProvider._usd_brl_year_observations(
            day.year, base_url, token, timeout
        )
        lower_bound = day - timedelta(days=7)
        eligible = [
            (obs_date, value) for obs_date, value in observations
            if lower_bound <= obs_date <= day and value > 0
        ]
        return max(eligible, key=lambda pair: pair[0])[1] if eligible else None

    @staticmethod
    @lru_cache(maxsize=32)
    def _usd_brl_year_observations(year: int, base_url: str, token: str, timeout: int):
        # One annual PTAX request is reused for all dividend events in the year,
        # avoiding one request per event during a multi-year backfill.
        start = date(year, 1, 1) - timedelta(days=7)
        end = min(date(year, 12, 31), date.today())
        headers = {"Authorization": f"Bearer {token}"} if token else {}
        response = requests.get(
            f"{base_url.rstrip('/')}/api/v2/currency/historical",
            params={"currency": "USD-BRL", "startDate": start.isoformat(),
                    "endDate": end.isoformat(), "sortOrder": "desc", "limit": "365"},
            headers=headers,
            timeout=timeout,
        )
        response.raise_for_status()
        payload = response.json()
        results = payload.get("results") or []
        observations = []
        for result in results:
            observations.extend(result.get("observations") or [])
        output = []
        for item in observations:
            obs_date = _date_from_value(item.get("date"))
            value = _d(item.get("value"))
            if obs_date and value > 0:
                output.append((obs_date, value))
        return tuple(sorted(output, key=lambda pair: pair[0]))



class BusinessQuantProventoProvider:
    """Dividendos de Stocks listadas nos EUA, valor por ação em USD."""

    def __init__(self, api_key: str, base_url: str = "https://data.businessquant.com", timeout: int = 15):
        self.api_key = api_key.strip()
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout

    def dividends(self, symbol: str, start_date: date, end_date: date) -> list[dict]:
        if not self.api_key:
            raise RuntimeError("BUSINESSQUANT_API_KEY não configurada")
        response = requests.get(
            f"{self.base_url}/dividends",
            params={"ticker": symbol.upper(), "mode": "dps", "api_key": self.api_key},
            timeout=self.timeout,
        )
        if response.status_code >= 400:
            # Business Quant autentica por query string; não propague a URL/token em exceções/logs.
            raise RuntimeError(f"Business Quant retornou HTTP {response.status_code} para {symbol.upper()}.")
        payload = response.json()
        if not isinstance(payload, dict) or not isinstance(payload.get("data"), list):
            raise ValueError("Resposta inesperada da Business Quant")
        events = []
        for item in payload["data"]:
            ex_date = _date_from_value(item.get("ex_date"))
            payment_date = _date_from_value(item.get("payment_date"))
            rate = _d(item.get("dividend"))
            if ex_date is None or rate <= 0 or not (start_date <= ex_date <= end_date):
                continue
            events.append({"symbol": symbol.upper(), "ex_date": ex_date,
                           "payment_date": payment_date, "rate": rate})
        return events


def _quantity_on_date(db, usuario_id: int, ativo_id: int, eligibility_date: date) -> Decimal:
    operations = db.scalars(
        select(Operacao)
        .where(Operacao.usuario_id == usuario_id, Operacao.ativo_id == ativo_id,
               Operacao.data_operacao <= eligibility_date)
        .order_by(Operacao.data_operacao.asc(), Operacao.id.asc())
    ).all()
    actions = db.scalars(select(CorporateAction).where(
        CorporateAction.ativo_id == ativo_id,
        CorporateAction.data_evento <= eligibility_date,
    ).order_by(CorporateAction.data_evento.asc(), CorporateAction.id.asc())).all()
    # Keep compatibility with lightweight operation-only database adapters.
    actions = [action for action in actions if hasattr(action, "data_evento")]
    if operations and not hasattr(operations[0], "data_operacao"):
        quantity = sum((_d(op.quantidade) if op.tipo == "COMPRA" else -_d(op.quantidade) for op in operations), ZERO)
        return max(quantity, ZERO)
    return quantity_after_history(operations, actions, eligibility_date)


def _user_asset_history(db, ativo_id: int, only_user: int | None = None) -> dict[int, date]:
    stmt = select(Operacao.usuario_id, func.min(Operacao.data_operacao)).where(
        Operacao.ativo_id == ativo_id, Operacao.tipo == "COMPRA"
    ).group_by(Operacao.usuario_id)
    if only_user is not None:
        stmt = stmt.where(Operacao.usuario_id == only_user)
    return {int(uid): first for uid, first in db.execute(stmt).all() if first is not None}


def _normalize_brapi_event(event: dict, asset_type: str):
    label = str(event.get("label") or "DIVIDENDO").upper()
    if "JCP" in label or "JUROS SOBRE CAPITAL" in label:
        tipo = "JCP"
    elif "AMORT" in label:
        tipo = "AMORTIZACAO"
    elif asset_type == "FII":
        tipo = "RENDIMENTO_FII"
    else:
        tipo = "DIVIDENDO"
    data_com = _date_from_value(event.get("lastDatePrior"))
    data_ex = _date_from_value(event.get("exDate"))
    data_pagamento = _date_from_value(event.get("paymentDate"))
    market = "USA" if asset_type in {"STOCK", "ETF"} else "B3"
    data_com, data_ex = resolve_provento_dates(data_com, data_ex, market)
    eligibility = data_com or (_previous_business_day(data_ex) if data_ex else None)
    # BRAPI's adjusted rate already reflects corporate actions. Position
    # quantity is independently reconstructed at eligibility, so use rawRate
    # to avoid applying bonus/split adjustments twice.
    rate = _d(event.get("rawRate"))
    if rate <= 0:
        rate = _d(event.get("rate"))
    adjusted_rate = _d(event.get("rate"))
    if rate <= 0 or eligibility is None:
        return None
    return tipo, data_com, data_ex, data_pagamento, eligibility, rate, adjusted_rate


def _normal_type(value: str) -> str:
    value = (value or "").upper()
    if value in {"JCP"}:
        return "JCP"
    if value in {"RENDIMENTO_FII", "RENDIMENTO", "DISTRIBUICAO"}:
        return "RENDIMENTO_FII"
    if value in {"AMORTIZACAO", "AMORTIZAÇÃO"}:
        return "AMORTIZACAO"
    return "DIVIDENDO"


def _match_existing(db, usuario_id: int, ativo_id: int, tipo: str,
                    data_com: date | None, data_ex: date | None,
                    payment_date: date | None, rate: Decimal,
                    quantity: Decimal, allowed_event_keys: set[str] | None = None,
                    provider_adjusted_rate: Decimal | None = None) -> Provento | None:
    candidates = db.scalars(select(Provento).where(
        Provento.usuario_id == usuario_id,
        Provento.ativo_id == ativo_id,
        or_(
            Provento.data_com == data_com if data_com else False,
            Provento.data_ex == data_ex if data_ex else False,
            Provento.data_pagamento == payment_date if payment_date else False,
        ),
    )).all()
    tolerance = Decimal("0.000001")
    automatic_candidates = []
    for item in candidates:
        item_origin = getattr(item, "origem", "MANUAL")
        item_key = getattr(item, "chave_externa", None)
        same_event_dates = (
            getattr(item, "data_com", None) == data_com
            and getattr(item, "data_ex", None) == data_ex
            and getattr(item, "data_pagamento", None) == payment_date
        )
        if (allowed_event_keys is not None and item_origin != "MANUAL"
                and item_origin != "YFINANCE" and item_key
                and item_key not in allowed_event_keys and not same_event_dates):
            continue
        if _normal_type(item.tipo) != _normal_type(tipo):
            continue
        existing_rate = _d(item.valor_por_unidade)
        if existing_rate and (
            abs(existing_rate - rate) <= tolerance
            or (provider_adjusted_rate is not None
                and abs(existing_rate - provider_adjusted_rate) <= tolerance)
        ):
            return item
        # Manually entered rates may be rounded to cents. Require quantity and gross
        # to match before treating a rounded rate as the same event.
        existing_quantity = _d(item.quantidade_base)
        if existing_quantity > 0 and existing_rate:
            expected_gross = existing_quantity * rate
            if (abs(existing_quantity - quantity) <= Decimal("0.00000001")
                    and abs(_d(item.valor_bruto) - expected_gross) <= Decimal("0.02")):
                return item
        # Some legacy rows have no rate but retain quantity and aggregate gross.
        if not existing_rate and existing_quantity > 0:
            implied = _d(item.valor_bruto) / existing_quantity
            if (abs(implied - rate) <= Decimal("0.005")
                    and abs(existing_quantity - quantity) <= Decimal("0.00000001")):
                return item
        # If the provider's adjusted rate is unavailable, a single automatic
        # event with identical dates is still safe to update. Never guess among
        # multiple same-date events; BRAPI's adjusted rate above disambiguates
        # those when rawRate differs.
        if same_event_dates and item_origin not in {"MANUAL", "YFINANCE"}:
            automatic_candidates.append(item)
    if len(automatic_candidates) == 1:
        return automatic_candidates[0]
    return None


def _audit(db, sync_id: int, uid: int, asset_id: int, provento_id: int | None,
           source: str, action: str, key: str | None, details: str):
    db.add(ProventoSyncAudit(
        sync_log_id=sync_id, usuario_id=uid, ativo_id=asset_id,
        provento_id=provento_id, origem=source, acao=action,
        chave_externa=key, detalhes=details[:2000],
    ))


def _currency_values(source_currency: str, gross: Decimal, tax: Decimal,
                     payment_date: date | None, brapi: BrapiProventoProvider) -> dict:
    if source_currency == "BRL":
        return {"moeda": "BRL", "cambio_brl": Decimal("1"),
                "valor_bruto_brl": gross, "imposto_brl": tax,
                "valor_liquido_brl": gross - tax}
    fx = None
    if payment_date:
        try:
            fx = brapi.historical_usd_brl(payment_date, brapi.base_url,
                                          brapi.token, brapi.timeout)
        except Exception:
            logger.exception("Falha consultando câmbio histórico USD/BRL em %s", payment_date)
    return {
        "moeda": source_currency,
        "cambio_brl": fx,
        "valor_bruto_brl": gross * fx if fx else None,
        "imposto_brl": tax * fx if fx else None,
        "valor_liquido_brl": (gross - tax) * fx if fx else None,
    }


def _upsert_event(db, sync_id: int, uid: int, asset: Ativo, source: str,
                  event_key: str, tipo: str, data_com: date | None,
                  data_ex: date | None, payment_date: date | None,
                  rate: Decimal, quantity: Decimal, currency: str,
                  status: str, note: str, stats: SyncStats,
                  brapi: BrapiProventoProvider, dry_run: bool,
                  provider_adjusted_rate: Decimal | None = None) -> None:
    gross = quantity * rate
    if gross <= 0:
        stats.eventos_ignorados += 1
        return
    existing_key = db.scalar(select(Provento).where(Provento.chave_externa == event_key))
    legacy_key = _event_key(source, uid, asset.codigo, tipo, data_com or data_ex or payment_date)
    existing = existing_key or _match_existing(
        db, uid, asset.id, tipo, data_com, data_ex, payment_date, rate, quantity,
        allowed_event_keys={event_key, legacy_key},
        provider_adjusted_rate=provider_adjusted_rate,
    )
    if existing:
        if existing.origem == "MANUAL":
            stats.manuais_conciliados += 1
            if not dry_run and not existing.chave_externa:
                existing.chave_externa = event_key
                _audit(db, sync_id, uid, asset.id, existing.id, source,
                       "CONCILIADO_MANUAL", event_key,
                       f"Evento da fonte {source} conciliado com lançamento manual #{existing.id}; valores manuais preservados.")
            return
        if existing.origem == "YFINANCE":
            stats.legados_conciliados += 1
            if not dry_run:
                tax_rate = prescribed_tax_rate(asset.tipo, tipo, data_com)
                tax_confirmed = tax_rate is not None
                tax = calculate_tax(gross, tax_rate) if tax_confirmed else ZERO
                cvals = _currency_values(currency, gross, tax, payment_date, brapi)
                existing.tipo = tipo
                existing.data_com = data_com
                existing.data_ex = data_ex
                existing.data_pagamento = payment_date
                existing.quantidade_base = quantity
                existing.valor_por_unidade = rate
                existing.valor_bruto = gross
                existing.imposto = tax
                existing.valor_liquido = gross - tax
                existing.moeda = currency
                existing.cambio_brl = cvals["cambio_brl"]
                existing.valor_bruto_brl = cvals["valor_bruto_brl"]
                existing.imposto_brl = cvals["imposto_brl"] if tax_confirmed else None
                existing.valor_liquido_brl = cvals["valor_liquido_brl"] if tax_confirmed else None
                existing.imposto_confirmado = tax_confirmed
                existing.status = status
                existing.origem = source
                existing.chave_externa = event_key
                existing.observacao = f"{note} Imposto calculado pela regra configurada: {tax_rate * 100:.2f}%." if tax_confirmed else note
                stats.proventos_atualizados += 1
                _audit(db, sync_id, uid, asset.id, existing.id, source,
                       "CONCILIADO_LEGADO_ATUALIZADO", event_key,
                       f"Registro yfinance legado #{existing.id} atualizado com fonte autoritativa; sem duplicação.")
            return
        if existing_key is None and existing.chave_externa and existing.origem in {"BRAPI_ACAO", "BRAPI_BDR", "BRAPI_FII", "BUSINESSQUANT"}:
            # A previous provider/version used a different idempotency key. Match the natural event and adopt the stable key.
            existing.chave_externa = event_key
        if dry_run:
            stats.proventos_atualizados += 1
            return
        tax_rate = prescribed_tax_rate(asset.tipo, tipo, data_com)
        tax_known = tax_rate is not None
        tax = calculate_tax(gross, tax_rate) if tax_known else ZERO
        cvals = _currency_values(currency, gross, tax, payment_date, brapi)
        existing.tipo = tipo
        existing.data_com = data_com
        existing.data_ex = data_ex
        existing.data_pagamento = payment_date
        existing.quantidade_base = quantity
        existing.valor_por_unidade = rate
        existing.valor_bruto = gross
        existing.imposto = tax
        existing.status = status
        existing.moeda = currency
        existing.cambio_brl = cvals["cambio_brl"]
        existing.valor_bruto_brl = cvals["valor_bruto_brl"]
        existing.imposto_brl = cvals["imposto_brl"] if tax_known else None
        existing.valor_liquido = gross - tax if tax_known else gross
        existing.valor_liquido_brl = cvals["valor_liquido_brl"] if tax_known else None
        existing.observacao = f"{note} Imposto calculado pela regra configurada: {tax_rate * 100:.2f}%." if tax_known else note
        stats.proventos_atualizados += 1
        _audit(db, sync_id, uid, asset.id, existing.id, source, "ATUALIZADO",
               event_key, "Registro automático reprocessado; dados da fonte atualizados.")
        return

    if dry_run:
        stats.proventos_criados += 1
        return
    tax_rate = prescribed_tax_rate(asset.tipo, tipo, data_com)
    tax_confirmed = tax_rate is not None
    tax = calculate_tax(gross, tax_rate) if tax_confirmed else ZERO
    cvals = _currency_values(currency, gross, tax, payment_date, brapi)
    item = Provento(
        usuario_id=uid, ativo_id=asset.id, tipo=tipo,
        data_com=data_com, data_ex=data_ex, data_pagamento=payment_date,
        quantidade_base=quantity, valor_por_unidade=rate,
        valor_bruto=gross, imposto=tax, valor_liquido=gross - tax,
        moeda=currency, cambio_brl=cvals["cambio_brl"],
        valor_bruto_brl=cvals["valor_bruto_brl"], imposto_brl=cvals["imposto_brl"] if tax_confirmed else None,
        valor_liquido_brl=cvals["valor_liquido_brl"] if tax_confirmed else None, imposto_confirmado=tax_confirmed,
        observacao=(f"{note} Imposto calculado pela regra configurada: {tax_rate * 100:.2f}%."
                    if tax_confirmed else note), origem=source, chave_externa=event_key,
        status=status,
    )
    db.add(item)
    db.flush()
    stats.proventos_criados += 1
    _audit(db, sync_id, uid, asset.id, item.id, source, "CRIADO",
           event_key, "Provento histórico importado; imposto calculado conforme regra configurada." if tax_confirmed
           else "Provento histórico importado sem regra de imposto aplicável; confirmação pendente.")


def sync_proventos(historico: bool = False, days_back: int = 731,
                   days_forward: int = 731, usuario_id: int | None = None,
                   start_date: date | None = None, end_date: date | None = None,
                   dry_run: bool = False) -> SyncStats:
    from dotenv import load_dotenv
    load_dotenv()

    today = date.today()
    if not historico:
        # Keep at least two full years on both sides of today, including leap
        # years, even when an older deployment still has smaller .env values.
        days_back = max(int(days_back), MIN_DAILY_SYNC_WINDOW_DAYS)
        days_forward = max(int(days_forward), MIN_DAILY_SYNC_WINDOW_DAYS)
    end_date = end_date or (today if historico else today + timedelta(days=days_forward))
    requested_start = start_date or (date(1900, 1, 1) if historico else today - timedelta(days=days_back))
    stats = SyncStats()
    error_messages: list[str] = []
    started = datetime.now()
    token = os.getenv("BRAPI_API_KEY", "").strip()
    base_url = os.getenv("BRAPI_BASE_URL", "https://brapi.dev")
    timeout = int(os.getenv("BRAPI_TIMEOUT", "15"))
    brapi = BrapiProventoProvider(base_url, token, timeout)
    bq = BusinessQuantProventoProvider(
        os.getenv("BUSINESSQUANT_API_KEY", ""),
        os.getenv("BUSINESSQUANT_BASE_URL", "https://data.businessquant.com"),
        int(os.getenv("BUSINESSQUANT_TIMEOUT", "15")),
    )

    cash_users: set[int] = set()
    with get_session() as db:
        log = ProventoSyncLog(status="RUNNING")
        db.add(log)
        db.commit()
        try:
            # Ativos inativos ainda podem ter proventos históricos devidos.
            stmt = select(Ativo).where(Ativo.tipo.in_(["ACAO", "FII", "STOCK", "ETF", "BDR"]))
            assets = db.scalars(stmt).all()
            for asset in assets:
                user_first_buy = _user_asset_history(db, asset.id, usuario_id)
                if not user_first_buy:
                    continue
                api_start = max(requested_start, min(user_first_buy.values()))
                if api_start > end_date:
                    continue
                stats.ativos_consultados += 1
                try:
                    if asset.tipo in {"ACAO", "BDR"}:
                        events = brapi.stocks_dividends(asset.codigo, api_start, end_date)
                        source = "BRAPI_BDR" if asset.tipo == "BDR" else "BRAPI_ACAO"
                        currency = "BRL"
                    elif asset.tipo == "FII":
                        events = brapi.fii_dividends(asset.codigo, api_start, end_date)
                        source, currency = "BRAPI_FII", "BRL"
                    else:
                        events = bq.dividends(asset.codigo, api_start, end_date)
                        source, currency = "BUSINESSQUANT", "USD"
                    stats.eventos_consultados += len(events)
                    for event in events:
                        provider_adjusted_rate = None
                        if source == "BUSINESSQUANT":
                            data_ex = _date_from_value(event.get("ex_date"))
                            data_com = _previous_business_day(data_ex, "USA") if data_ex else None
                            data_com, data_ex = resolve_provento_dates(data_com, data_ex, "USA")
                            payment_date = _date_from_value(event.get("payment_date"))
                            rate = _d(event.get("rate"))
                            tipo = "DIVIDENDO"
                            eligibility = _previous_business_day(data_ex) if data_ex else None
                            symbol = str(event.get("symbol") or asset.codigo).upper()
                            note = "Importado via Business Quant; valor por ação em USD. Imposto não informado."
                        else:
                            parsed = _normalize_brapi_event(event, asset.tipo)
                            if parsed is None:
                                stats.eventos_ignorados += 1
                                continue
                            (tipo, data_com, data_ex, payment_date, eligibility,
                             rate, provider_adjusted_rate) = parsed
                            symbol = str(event.get("symbol") or asset.codigo).upper()
                            note = str(event.get("remarks") or "Importado via BRAPI; imposto não informado pela API.")
                        reference_date = data_com or data_ex or payment_date
                        if not reference_date or not eligibility or rate <= 0:
                            stats.eventos_ignorados += 1
                            continue
                        # Ignore future ex-dates in a historical backfill. Daily sync may retain announced events as pending.
                        if historico and reference_date > today:
                            stats.eventos_ignorados += 1
                            continue
                        status = "PAGO" if payment_date and payment_date <= today else "PENDENTE"
                        for uid, first_buy in user_first_buy.items():
                            if eligibility < first_buy:
                                stats.eventos_ignorados += 1
                                continue
                            quantity = _quantity_on_date(db, uid, asset.id, eligibility)
                            if quantity <= 0:
                                stats.eventos_ignorados += 1
                                continue
                            key = _event_key(
                                source, uid, symbol, tipo, reference_date,
                                data_com=data_com, data_ex=data_ex,
                                payment_date=payment_date, rate=rate,
                                provider_id=_provider_event_id(event),
                            )
                            _upsert_event(
                                db, int(log.id), uid, asset, source, key, tipo,
                                data_com, data_ex, payment_date, rate, quantity,
                                currency, status, note, stats, brapi, dry_run,
                                provider_adjusted_rate=provider_adjusted_rate,
                            )
                            if not dry_run:
                                cash_users.add(int(uid))
                    db.flush()
                except Exception as exc:
                    stats.erros += 1
                    error_messages.append(f"{asset.codigo} ({asset.tipo}): {exc}")
                    logger.exception("Erro sincronizando %s (%s)", asset.codigo, asset.tipo)
            if not dry_run:
                for uid in cash_users:
                    rebuild_cash_ledger(db, uid)
            log.status = "DRY_RUN" if dry_run else ("SUCCESS" if stats.erros == 0 else "PARTIAL")
            log.ativos_consultados = stats.ativos_consultados
            log.eventos_consultados = stats.eventos_consultados
            log.proventos_criados = stats.proventos_criados
            log.proventos_atualizados = stats.proventos_atualizados
            log.manuais_conciliados = stats.manuais_conciliados
            log.legados_conciliados = stats.legados_conciliados
            log.eventos_ignorados = stats.eventos_ignorados
            log.erros = stats.erros
            log.finalizado_em = datetime.now()
            log.mensagem = (
                f"modo={'histórico' if historico else 'diário'}; janela={requested_start.isoformat()}..{end_date.isoformat()}; "
                f"dry_run={dry_run}; duração={datetime.now() - started}. "
                + ("Erros: " + " | ".join(error_messages[:15]) if error_messages else "Sem erros por ativo.")
            )[:60000]
            db.commit()
        except Exception as exc:
            log.status = "ERROR"
            log.finalizado_em = datetime.now()
            log.erros = stats.erros + 1
            log.mensagem = str(exc)
            db.commit()
            raise
    return stats


def backfill_proventos(usuario_id: int | None = None, start_date: date | None = None,
                       end_date: date | None = None, dry_run: bool = False) -> SyncStats:
    return sync_proventos(historico=True, usuario_id=usuario_id,
                          start_date=start_date, end_date=end_date, dry_run=dry_run)


def last_sync() -> ProventoSyncLog | None:
    with get_session() as db:
        return db.scalar(select(ProventoSyncLog).order_by(ProventoSyncLog.id.desc()).limit(1))
