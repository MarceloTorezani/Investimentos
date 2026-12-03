from __future__ import annotations

import hashlib
import logging
import os
import re
import unicodedata
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

import requests
from sqlalchemy import func, select
from sqlalchemy.orm import joinedload

from config.database import get_session
from database.corporate_action_models import CorporateAction
from database.investment_models import Ativo, Operacao
from database.models import Usuario
from database.snapshot_models import PortfolioSnapshot
from services.provento_tax import next_business_day

logger = logging.getLogger(__name__)
ZERO = Decimal("0")
ACTION_TYPES = ("DESDOBRAMENTO", "GRUPAMENTO", "BONIFICACAO")


def _d(value) -> Decimal | None:
    if value is None or value == "":
        return None
    try:
        raw = str(value).strip().replace(" ", "")
        if "," in raw:
            raw = raw.replace(".", "").replace(",", ".")
        result = Decimal(raw)
        return result if result.is_finite() else None
    except (InvalidOperation, ValueError, TypeError):
        return None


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


def _normalized(value: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", value.casefold()) if not unicodedata.combining(c))


def _require_admin(db, usuario_id: int) -> None:
    is_admin = db.scalar(select(Usuario.id).where(
        Usuario.id == usuario_id, Usuario.ativo.is_(True), Usuario.eh_admin.is_(True)
    ))
    if not is_admin:
        raise PermissionError("Apenas um administrador pode manter os eventos corporativos globais.")


def _recalculate_affected_snapshots() -> int:
    """Rebuild monthly history for every user after a global event changes."""
    from services.monthly_snapshot_rebuild_service import rebuild_monthly_snapshots

    with get_session() as db:
        user_ids = db.scalars(select(PortfolioSnapshot.usuario_id).distinct()).all()
    updated = 0
    for user_id in user_ids:
        try:
            result = rebuild_monthly_snapshots(int(user_id))
            updated += int(result.get("atualizados", 0)) + int(result.get("criados", 0))
            for message in result.get("erros", []) + result.get("ignorados", []):
                logger.warning("Snapshot do usuário %s não reconstruído após evento global: %s", user_id, message)
        except Exception:
            logger.exception("Falha ao recalcular snapshots após evento global para o usuário %s", user_id)
    return updated


def list_action_assets() -> list[Ativo]:
    with get_session() as db:
        return list(db.scalars(
            select(Ativo).join(Operacao, Operacao.ativo_id == Ativo.id)
            .where(Ativo.tipo.in_(["ACAO", "BDR", "STOCK", "ETF"]))
            .distinct().order_by(Ativo.codigo)
        ).all())


def list_corporate_actions(ativo_ids: list[int] | None = None) -> list[CorporateAction]:
    stmt = select(CorporateAction).options(joinedload(CorporateAction.ativo))
    if ativo_ids is not None:
        if not ativo_ids:
            return []
        stmt = stmt.where(CorporateAction.ativo_id.in_(ativo_ids))
    with get_session() as db:
        return list(db.scalars(stmt.order_by(CorporateAction.data_evento, CorporateAction.id)).all())


def events_for_asset(db, ativo_id: int, as_of: date | None = None) -> list[CorporateAction]:
    stmt = select(CorporateAction).where(CorporateAction.ativo_id == ativo_id)
    if as_of is not None:
        stmt = stmt.where(CorporateAction.data_evento <= as_of)
    return list(db.scalars(stmt.order_by(CorporateAction.data_evento, CorporateAction.id)).all())


def _event_key(source: str, code: str, kind: str, effective_date: date, com_date: date | None) -> str:
    raw = "|".join((source, code.upper(), kind, effective_date.isoformat(), com_date.isoformat() if com_date else ""))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _normalize_brapi_event(row: dict) -> dict | None:
    label = _normalized(str(row.get("label") or ""))
    if "bonific" in label:
        kind = "BONIFICACAO"
    elif "desdobr" in label or "split" in label:
        kind = "DESDOBRAMENTO"
    elif "grup" in label or "reverse" in label or "inplit" in label:
        kind = "GRUPAMENTO"
    else:
        return None
    factor = _d(row.get("factor"))
    effective = _date(row.get("exDate"))
    com_date = _date(row.get("lastDatePrior"))
    inferred_ex_date = kind == "BONIFICACAO" and effective is None and com_date is not None
    if inferred_ex_date:
        effective = next_business_day(com_date, "B3")
    if factor is None or factor <= ZERO or effective is None or (kind == "BONIFICACAO" and com_date is None):
        return None
    remarks = str(row.get("remarks") or row.get("completeFactor") or "").strip()
    if inferred_ex_date:
        fallback_note = "Data EX estimada: próximo dia útil após a Data COM (Data EX ausente na BRAPI)."
        remarks = f"{remarks} | {fallback_note}" if remarks else fallback_note
    return {
        "tipo": kind, "data_evento": effective, "data_com": com_date,
        "fator": factor, "observacao": remarks or None,
    }


def _factor_from_notes(notes: str) -> Decimal | None:
    text = _normalized(notes)
    percent = re.search(r"(\d+(?:[.,]\d+)?)\s*%", text)
    if percent:
        value = _d(percent.group(1))
        if value is not None and value > ZERO:
            return Decimal("1") + value / Decimal("100")
    ratio = re.search(r"(\d+(?:[.,]\d+)?)\s*(?:for|:)\s*(\d+(?:[.,]\d+)?)", text)
    if ratio:
        numerator, denominator = _d(ratio.group(1)), _d(ratio.group(2))
        if numerator and denominator and denominator > ZERO:
            return numerator / denominator
    return None


def _normalize_businessquant_event(row: dict) -> dict | None:
    action = _normalized(str(row.get("action") or ""))
    notes = str(row.get("notes") or "")
    if action == "split":
        factor = _d(row.get("value"))
        kind = "GRUPAMENTO" if "reverse" in _normalized(notes) or (factor is not None and factor < Decimal("1")) else "DESDOBRAMENTO"
    elif action in {"dividend", "stock_dividend"} and any(
        word in _normalized(notes) for word in ("stock dividend", "share dividend", "stock distribution", "bonus issue")
    ):
        kind = "BONIFICACAO"
        factor = _factor_from_notes(notes)
    else:
        return None
    effective = _date(row.get("date"))
    com_date = _date(row.get("last_date_prior") or row.get("record_date") or row.get("ex_date"))
    if factor is None or factor <= ZERO or effective is None or (kind == "BONIFICACAO" and com_date is None):
        return None
    return {"tipo": kind, "data_evento": effective, "data_com": com_date, "fator": factor, "observacao": notes or None}


def _store_event(db, asset: Ativo, source: str, event: dict) -> tuple[str, CorporateAction | None]:
    key = _event_key(source, asset.codigo, event["tipo"], event["data_evento"], event["data_com"])
    existing = db.scalar(select(CorporateAction).where(
        CorporateAction.ativo_id == asset.id, CorporateAction.tipo == event["tipo"],
        CorporateAction.data_evento == event["data_evento"],
    ))
    if existing is not None:
        if existing.origem == "MANUAL_ADMIN":
            return "ignored", existing
        changed = (
            existing.fator != event["fator"] or existing.data_com != event["data_com"]
            or existing.chave_externa != key or existing.origem != source
        )
        existing.fator = event["fator"]
        existing.data_com = event["data_com"]
        existing.origem = source
        existing.chave_externa = key
        existing.observacao = event.get("observacao")
        return ("updated" if changed else "unchanged"), existing
    row = CorporateAction(
        ativo_id=asset.id, tipo=event["tipo"], data_evento=event["data_evento"],
        data_com=event["data_com"], fator=event["fator"], origem=source,
        chave_externa=key, observacao=event.get("observacao"),
    )
    db.add(row)
    return "created", row


def sync_global_corporate_actions() -> dict[str, int]:
    """Fetch global B3 and US stock/ETF splits and bonus-share events."""
    stats = {"ativos": 0, "eventos": 0, "criados": 0, "atualizados": 0, "ignorados": 0, "erros": 0, "snapshots_recalculados": 0}
    with get_session() as db:
        rows = db.execute(
            select(Ativo.id, Ativo.codigo, Ativo.tipo, func.min(Operacao.data_operacao))
            .join(Operacao, Operacao.ativo_id == Ativo.id)
            .where(Ativo.tipo.in_(["ACAO", "BDR", "STOCK", "ETF"]))
            .group_by(Ativo.id, Ativo.codigo, Ativo.tipo)
        ).all()
        asset_map = {str(code).upper(): {"id": int(asset_id), "codigo": str(code).upper(), "tipo": tipo, "inicio": start}
                     for asset_id, code, tipo, start in rows}
    if not asset_map:
        return stats

    base_url = os.getenv("BRAPI_BASE_URL", "https://brapi.dev").rstrip("/")
    brapi_key = os.getenv("BRAPI_API_KEY", "").strip()
    bq_key = os.getenv("BUSINESSQUANT_API_KEY", "").strip()
    timeout = int(os.getenv("CORPORATE_ACTIONS_TIMEOUT", "20"))
    brapi_assets = [a for a in asset_map.values() if a["tipo"] in {"ACAO", "BDR"}]
    bq_assets = [a for a in asset_map.values() if a["tipo"] in {"STOCK", "ETF"}]
    api_events: list[tuple[str, str, dict]] = []

    for offset in range(0, len(brapi_assets), 25):
        batch = brapi_assets[offset:offset + 25]
        symbols = ",".join(item["codigo"] for item in batch)
        start = min(item["inicio"] for item in batch).isoformat()
        try:
            response = requests.get(
                f"{base_url}/api/v2/stocks/dividends",
                params={"symbols": symbols, "startDate": start,
                        "endDate": (date.today() + timedelta(days=365)).isoformat(), "sortOrder": "asc"},
                headers={"Authorization": f"Bearer {brapi_key}"} if brapi_key else {}, timeout=timeout,
            )
            response.raise_for_status()
            payload = response.json()
            for result in payload.get("results") or []:
                code = str(result.get("requestedSymbol") or result.get("symbol") or "").upper()
                if code not in asset_map:
                    continue
                for row in (result.get("data") or {}).get("stockDividends") or []:
                    normalized = _normalize_brapi_event(row)
                    if normalized:
                        api_events.append((code, "BRAPI", normalized))
                    else:
                        stats["ignorados"] += 1
        except Exception as exc:
            stats["erros"] += len(batch)
            logger.warning("BRAPI corporate actions failed for %s: %s", symbols, exc)

    if bq_assets and not bq_key:
        logger.warning("BUSINESSQUANT_API_KEY ausente; eventos internacionais não foram sincronizados")
        stats["erros"] += len(bq_assets)
    for offset in range(0, len(bq_assets), 10):
        batch = bq_assets[offset:offset + 10]
        symbols = ",".join(item["codigo"] for item in batch)
        if not bq_key:
            break
        try:
            page = 1
            total_pages = 1
            while page <= total_pages:
                response = requests.get(
                    f"{os.getenv('BUSINESSQUANT_BASE_URL', 'https://data.businessquant.com').rstrip('/')}/corporate_actions",
                    params={"ticker": symbols, "action": "split,dividend", "period": "max", "limit": "10000",
                            "page": str(page), "api_key": bq_key}, timeout=timeout,
                )
                if response.status_code >= 400:
                    raise RuntimeError(f"HTTP {response.status_code}")
                payload = response.json()
                data = payload.get("data")
                if not isinstance(data, list):
                    raise ValueError("Resposta inesperada da Business Quant")
                total_pages = int(((payload.get("metadata") or {}).get("pagination") or {}).get("total_pages") or 1)
                for row in data:
                    code = str(row.get("ticker") or "").upper()
                    if code not in asset_map:
                        continue
                    normalized = _normalize_businessquant_event(row)
                    if normalized:
                        api_events.append((code, "BUSINESSQUANT", normalized))
                    elif _normalized(str(row.get("action") or "")) == "split":
                        stats["ignorados"] += 1
                    elif _normalized(str(row.get("action") or "")) in {"dividend", "stock_dividend"}:
                        notes = _normalized(str(row.get("notes") or ""))
                        if any(word in notes for word in ("stock dividend", "share dividend", "stock distribution", "bonus issue")):
                            stats["ignorados"] += 1
                page += 1
        except Exception as exc:
            stats["erros"] += len(batch)
            # Do not log exception text: request URLs contain the Business Quant API key.
            logger.warning("Business Quant corporate actions failed for %s (%s)", symbols, type(exc).__name__)

    stats["ativos"] = len(asset_map)
    stats["eventos"] = len(api_events)
    with get_session() as db:
        for code, source, event in api_events:
            asset = db.get(Ativo, asset_map[code]["id"])
            if asset is None:
                continue
            status, _ = _store_event(db, asset, source, event)
            if status == "created":
                stats["criados"] += 1
            elif status == "updated":
                stats["atualizados"] += 1
            elif status == "ignored":
                stats["ignorados"] += 1
        db.commit()
    if stats["criados"] or stats["atualizados"]:
        stats["snapshots_recalculados"] = _recalculate_affected_snapshots()
    return stats


def create_manual_action(usuario_id: int, *, ativo_id: int, tipo: str, data_evento: date,
                         data_com: date | None, fator, valor_custo_unitario=None, cambio_brl=1,
                         observacao: str | None = None) -> tuple[bool, str]:
    try:
        if tipo not in ACTION_TYPES:
            raise ValueError("Tipo de evento corporativo inválido.")
        factor = _d(fator)
        if factor is None or factor <= ZERO:
            raise ValueError("O fator deve ser maior que zero.")
        if data_com and data_com > data_evento:
            raise ValueError("Confira as datas de efetivação e Data COM.")
        cost = None if valor_custo_unitario in (None, "") else _d(valor_custo_unitario)
        fx = _d(cambio_brl)
        if tipo == "BONIFICACAO" and (cost is None or cost < ZERO):
            raise ValueError("Informe o custo atribuído por ação bonificada.")
        if tipo == "BONIFICACAO" and factor <= Decimal("1"):
            raise ValueError("O fator da bonificação deve ser maior que 1.")
        if tipo == "BONIFICACAO" and data_com is None:
            raise ValueError("Informe a Data COM para calcular corretamente as ações bonificadas.")
        if tipo == "DESDOBRAMENTO" and factor <= Decimal("1"):
            raise ValueError("O fator do desdobramento deve ser maior que 1.")
        if tipo == "GRUPAMENTO" and factor >= Decimal("1"):
            raise ValueError("O fator do grupamento deve ser menor que 1.")
        if fx is None or fx <= ZERO:
            raise ValueError("O câmbio BRL deve ser maior que zero.")
        with get_session() as db:
            _require_admin(db, usuario_id)
            asset = db.get(Ativo, ativo_id)
            if not asset or asset.tipo not in {"ACAO", "BDR", "STOCK", "ETF"}:
                raise ValueError("Ativo não encontrado ou fora do escopo de ações.")
            existing = db.scalar(select(CorporateAction).where(
                CorporateAction.ativo_id == ativo_id, CorporateAction.tipo == tipo,
                CorporateAction.data_evento == data_evento,
            ))
            if existing:
                existing.data_com = data_com
                existing.fator = factor
                existing.valor_custo_unitario = cost
                existing.cambio_brl = fx
                existing.origem = "MANUAL_ADMIN"
                existing.observacao = observacao.strip() if observacao and observacao.strip() else None
            else:
                db.add(CorporateAction(
                    ativo_id=ativo_id, tipo=tipo, data_evento=data_evento, data_com=data_com,
                    fator=factor, valor_custo_unitario=cost, cambio_brl=fx,
                    origem="MANUAL_ADMIN", observacao=observacao.strip() if observacao and observacao.strip() else None,
                ))
            db.commit()
        _recalculate_affected_snapshots()
        return True, "Evento corporativo global salvo e aplicado às carteiras."
    except Exception as exc:
        return False, str(exc)


def update_bonus_tax_cost(usuario_id: int, event_id: int, *, valor_custo_unitario, cambio_brl=1) -> tuple[bool, str]:
    try:
        cost = _d(valor_custo_unitario)
        fx = _d(cambio_brl)
        if cost is None or cost < ZERO:
            raise ValueError("O custo por ação bonificada não pode ser negativo.")
        if fx is None or fx <= ZERO:
            raise ValueError("O câmbio BRL deve ser maior que zero.")
        with get_session() as db:
            _require_admin(db, usuario_id)
            event = db.scalar(select(CorporateAction).where(CorporateAction.id == event_id))
            if not event or event.tipo != "BONIFICACAO":
                return False, "Bonificação não encontrada."
            event.valor_custo_unitario = cost
            event.cambio_brl = fx
            if event.observacao:
                event.observacao = event.observacao + " | custo fiscal informado pelo administrador"
            else:
                event.observacao = "Custo fiscal informado pelo administrador"
            db.commit()
        _recalculate_affected_snapshots()
        return True, "Custo fiscal global da bonificação atualizado para todas as carteiras."
    except Exception as exc:
        return False, str(exc)
