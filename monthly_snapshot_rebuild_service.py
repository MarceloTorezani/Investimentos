"""Rebuild month-end portfolio snapshots using provider historical series."""

from __future__ import annotations

import json
from bisect import bisect_right
from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import delete, desc, select
from sqlalchemy.orm import joinedload

from config.database import get_session
from database.cash_models import CashMovement
from database.corporate_action_models import CorporateAction
from database.fixed_income_models import PortfolioSnapshotRendaFixaItem, RendaFixa, RendaFixaMovimentacao
from database.investment_models import Operacao
from database.proventos_models import Provento
from database.snapshot_models import PortfolioSnapshot, PortfolioSnapshotItem
from database.snapshot_audit_models import SnapshotRebuildAudit
from services.brapi_fixed_income import MacroObservation, TreasuryQuote, fetch_macro_series, list_treasury_quotes
from services.cash_service import SYSTEM_ORIGINS, rebuild_cash_ledger
from services.corporate_action_math import apply_corporate_action, ordered_history
from services.fixed_income_service import _calculate_one, _realized_result
from services.historical_market_data import HistoricalMarketData
from services.snapshot_service import _d, _now_sp

ZERO = Decimal("0")


def _month_ends(start: date, end: date) -> list[date]:
    cursor = date(start.year, start.month, 1)
    dates = []
    while cursor <= end:
        dates.append(date(cursor.year, cursor.month, monthrange(cursor.year, cursor.month)[1]))
        if cursor.month == 12:
            cursor = date(cursor.year + 1, 1, 1)
        else:
            cursor = date(cursor.year, cursor.month + 1, 1)
    return [day for day in dates if day <= end]


def _last_complete_month_end(today: date) -> date:
    return date(today.year, today.month, 1) - timedelta(days=1)


def _asof(points: list, day: date):
    if not points:
        return None
    dates = [point.date for point in points]
    index = bisect_right(dates, day) - 1
    return points[index] if index >= 0 else None


def _treasury_quote(record: RendaFixa, point) -> TreasuryQuote:
    return TreasuryQuote(
        symbol=record.tesouro_symbol or "",
        titulo=record.tesouro_titulo or record.descricao,
        bond_type=record.tesouro_titulo or record.descricao,
        indexer=(record.indexador or "").lower(), coupon_type="",
        maturity_date=record.data_vencimento, base_date=point.date,
        buy_rate=point.buy_rate, sell_rate=point.sell_rate,
        buy_price=point.buy_price, sell_price=point.sell_price,
        base_price=point.base_price,
    )


def _historical_fx(points: list[tuple[date, Decimal]], day: date) -> Decimal | None:
    if not points:
        return None
    dates = [item[0] for item in points]
    index = bisect_right(dates, day) - 1
    return points[index][1] if index >= 0 else None


def _state_at(operations, actions, day: date):
    states: dict[int, dict] = {}
    purchases = sales = realized = ZERO
    operations_by_asset: dict[int, list] = {}
    for operation in operations:
        if operation.data_operacao <= day:
            operations_by_asset.setdefault(int(operation.ativo_id), []).append(operation)
    actions_by_asset: dict[int, list] = {}
    for action in actions:
        if action.data_evento <= day:
            actions_by_asset.setdefault(int(action.ativo_id), []).append(action)

    for asset_id, asset_operations in operations_by_asset.items():
        state = {"asset": asset_operations[0].ativo, "quantity": ZERO, "cost": ZERO, "cost_original": ZERO}
        states[asset_id] = state
        for _, _, _, entry_type, entry, bonus_entitlement in ordered_history(
            asset_operations, actions_by_asset.get(asset_id, []), day
        ):
            if entry_type == "ACTION":
                apply_corporate_action(state, entry, bonus_entitlement)
                continue
            fx = _d(entry.cambio_brl) or Decimal("1")
            total_brl = _d(entry.valor_total) * fx
            quantity = _d(entry.quantidade)
            if entry.tipo == "COMPRA":
                state["quantity"] += quantity
                state["cost"] += total_brl
                state["cost_original"] += _d(entry.valor_total)
                purchases += total_brl
            else:
                sales += total_brl
                if state["quantity"] <= ZERO or quantity > state["quantity"]:
                    raise ValueError(f"Histórico inconsistente para {entry.ativo.codigo} em {entry.data_operacao:%d/%m/%Y}.")
                unit_cost = state["cost"] / state["quantity"]
                sold_cost = unit_cost * quantity
                realized += total_brl - sold_cost
                before_quantity = state["quantity"]
                state["quantity"] -= quantity
                state["cost"] -= sold_cost
                state["cost_original"] -= state["cost_original"] / before_quantity * quantity
    return states, purchases, sales, realized


def _rebuild_monthly_snapshots(usuario_id: int, *, today: date | None = None) -> dict[str, object]:
    """Fetches history and replaces month-end snapshots since the first application.

    Proventos are backfilled first so historical cash and return calculations
    use the provider events already reconciled to each user's eligibility.
    """
    from services.provento_sync_service import backfill_proventos

    today = today or _now_sp().date()
    end_date = today if today.day == monthrange(today.year, today.month)[1] else _last_complete_month_end(today)
    if end_date < date(1900, 1, 1):
        return {"criados": 0, "atualizados": 0, "ignorados": [], "erros": ["Data final inválida."]}

    dividend_sync = backfill_proventos(usuario_id=usuario_id, end_date=end_date, dry_run=False)
    if dividend_sync.erros:
        return {
            "criados": 0, "atualizados": 0, "ignorados": [],
            "erros": [f"Recuperação histórica de proventos encontrou {dividend_sync.erros} erro(s); snapshots não foram gravados."],
            "proventos_criados": dividend_sync.proventos_criados,
            "proventos_atualizados": dividend_sync.proventos_atualizados,
        }
    try:
        with get_session() as db:
            rebuild_cash_ledger(db, usuario_id)
            db.commit()
    except Exception as exc:
        return {"criados": 0, "atualizados": 0, "ignorados": [], "erros": [f"Não foi possível reconstruir o caixa histórico: {exc}"]}

    removed = 0
    with get_session() as db:
        operations = db.scalars(select(Operacao).options(joinedload(Operacao.ativo)).where(
            Operacao.usuario_id == usuario_id,
        ).order_by(Operacao.data_operacao, Operacao.id)).all()
        records = db.scalars(select(RendaFixa).where(
            RendaFixa.usuario_id == usuario_id,
        ).order_by(RendaFixa.data_aplicacao, RendaFixa.id)).all()
        rf_movements = db.scalars(select(RendaFixaMovimentacao).where(
            RendaFixaMovimentacao.usuario_id == usuario_id,
        ).order_by(RendaFixaMovimentacao.data_movimentacao, RendaFixaMovimentacao.id)).all()
        asset_ids = sorted({int(operation.ativo_id) for operation in operations})
        actions = db.scalars(select(CorporateAction).where(
            CorporateAction.ativo_id.in_(asset_ids),
        ).order_by(CorporateAction.data_evento, CorporateAction.id)).all() if asset_ids else []
        proventos = db.scalars(select(Provento).where(
            Provento.usuario_id == usuario_id,
        ).order_by(Provento.data_com, Provento.data_pagamento, Provento.id)).all()
        cash = db.scalars(select(CashMovement).where(
            CashMovement.usuario_id == usuario_id,
            CashMovement.origem_tipo.in_(SYSTEM_ORIGINS),
        ).order_by(CashMovement.data_movimentacao, CashMovement.id)).all()
        earliest_dates = [op.data_operacao for op in operations if op.tipo == "COMPRA"]
        earliest_dates.extend(m.data_movimentacao for m in rf_movements if m.tipo == "APLICACAO")
        assets_by_id = {int(op.ativo_id): op.ativo for op in operations}
    if not earliest_dates:
        return {"criados": 0, "atualizados": 0, "ignorados": [], "erros": ["Usuário sem aplicações de renda variável ou renda fixa."]}

    start_date = min(earliest_dates)
    dates = _month_ends(start_date, end_date)
    if not dates:
        return {"criados": 0, "atualizados": 0, "ignorados": [], "erros": []}

    loader = HistoricalMarketData()
    assets = list(assets_by_id.values())
    prices_by_asset, price_errors = loader.equity_prices(assets, start_date, end_date)
    needs_fx = any(asset.moeda == "USD" for asset in assets) or any(m.moeda == "USD" for m in cash)
    fx_points, fx_errors = loader.usd_brl(start_date - timedelta(days=10), end_date) if needs_fx else ([], [])

    symbols = set()
    legacy_treasury_records = [record for record in records if record.produto == "Tesouro Direto" and not record.tesouro_symbol]
    symbol_by_record = {int(record.id): record.tesouro_symbol for record in records if record.tesouro_symbol}
    treasury_mapping_errors = []
    if legacy_treasury_records:
        try:
            from services.fixed_income_service import _treasury_quote_for_record
            current_quotes = {quote.symbol: quote for quote in list_treasury_quotes()}
            for record in legacy_treasury_records:
                quote = _treasury_quote_for_record(record, current_quotes)
                if quote:
                    symbol_by_record[int(record.id)] = quote.symbol
        except Exception as exc:
            treasury_mapping_errors.append(f"Não foi possível associar títulos antigos do Tesouro: {exc}")
    symbols.update(symbol for symbol in symbol_by_record.values() if symbol)
    treasury_history, treasury_errors = loader.treasury_prices(symbols, start_date, end_date)
    treasury_errors = treasury_mapping_errors + treasury_errors

    indexers = {record.indexador for record in records if record.produto != "Tesouro Direto"}
    macro_symbols = set()
    if indexers & {"% do CDI", "CDI+"}:
        macro_symbols.add("cdi")
    if "SELIC" in indexers:
        macro_symbols.add("selic")
    if indexers & {"IPCA", "IPCA+"}:
        macro_symbols.add("ipca")
    macro_data: dict[str, list[MacroObservation]] = {}
    macro_errors = []
    if macro_symbols:
        try:
            macro_data = fetch_macro_series(macro_symbols, start_date - timedelta(days=30), end_date)
        except Exception as exc:
            macro_errors.append(f"Histórico de índices: {exc}")

    global_errors = list(dict.fromkeys(fx_errors + macro_errors + treasury_errors))
    if global_errors:
        return {
            "criados": 0, "atualizados": 0, "ignorados": [], "erros": global_errors,
            "proventos_criados": dividend_sync.proventos_criados,
            "proventos_atualizados": dividend_sync.proventos_atualizados,
        }

    operations_by_day = sorted(operations, key=lambda op: (op.data_operacao, op.id))
    rf_by_id: dict[int, list] = {}
    for movement in rf_movements:
        rf_by_id.setdefault(int(movement.renda_fixa_id), []).append(movement)
    prices_by_id = prices_by_asset
    dividends_by_payment = sorted(
        (item for item in proventos if item.status == "PAGO" and item.imposto_confirmado
         and item.data_pagamento is not None and item.valor_liquido_brl is not None),
        key=lambda item: (item.data_pagamento, item.id),
    )
    cash_by_day = sorted(cash, key=lambda item: (item.data_movimentacao, item.id))
    ignored = []
    incomplete_months = []
    zero_wealth_months = []
    created = updated = 0

    # Precompute month calculations before writing so provider gaps never create partial snapshots.
    calculated_months = []
    for day in dates:
        try:
            states, purchases, sales, realized = _state_at(operations_by_day, actions, day)
            cash_balances = {"BRL": ZERO, "USD": ZERO}
            for movement in cash_by_day:
                if movement.data_movimentacao > day:
                    break
                cash_balances[movement.moeda] = cash_balances.get(movement.moeda, ZERO) + _d(movement.valor)
            fx = _historical_fx(fx_points, day) if needs_fx else None
            if cash_balances["USD"] and fx is None:
                raise ValueError("falta câmbio histórico para o saldo de caixa em USD")

            position_rows = []
            market_total = cost_total = unrealized_total = ZERO
            for asset_id, state in states.items():
                quantity = state["quantity"]
                if quantity <= ZERO:
                    continue
                asset = state["asset"]
                point = _asof(prices_by_id.get(asset_id, []), day)
                if point is None:
                    raise ValueError(f"cotação histórica ausente para {asset.codigo}")
                price_original = point.close
                if asset.moeda == "USD":
                    if fx is None:
                        raise ValueError(f"falta câmbio histórico para {asset.codigo}")
                    price_brl = price_original * fx
                else:
                    price_brl = price_original
                market_value = quantity * price_brl
                cost = state["cost"]
                unrealized = market_value - cost
                avg_original = state["cost_original"] / quantity
                position_rows.append({
                    "asset": asset, "quantity": quantity, "cost": cost,
                    "market": market_value, "unrealized": unrealized,
                    "avg_original": avg_original, "price_original": price_original,
                    "price_brl": price_brl,
                })
                market_total += market_value
                cost_total += cost
                unrealized_total += unrealized

            rf_rows = []
            rf_movements_as_of = [m for m in rf_movements if m.data_movimentacao <= day]
            realized += _realized_result(rf_movements_as_of)
            purchases += sum((_d(m.valor) for m in rf_movements_as_of if m.tipo == "APLICACAO"), ZERO)
            sales += sum((_d(m.valor) for m in rf_movements_as_of if m.tipo in {"RESGATE", "JUROS", "AMORTIZACAO"}), ZERO)
            sales -= sum((_d(m.valor) for m in rf_movements_as_of if m.tipo == "IMPOSTO"), ZERO)
            for record in records:
                record_movements = rf_by_id.get(int(record.id), [])
                treasury_prices = {}
                if record.produto == "Tesouro Direto":
                    symbol = symbol_by_record.get(int(record.id))
                    point = _asof(treasury_history.get(symbol or "", []), day)
                    if point is None:
                        # A bond not yet issued or not yet held need not block a month.
                        if any(m.tipo == "APLICACAO" and m.data_movimentacao <= day for m in record_movements):
                            raise ValueError(f"preço histórico do Tesouro Direto ausente para {record.tesouro_titulo or record.descricao}")
                        continue
                    treasury_prices[symbol] = _treasury_quote(record, point)
                item = _calculate_one(record, record_movements, macro_data, treasury_prices, day)
                if item.get("calculation_error"):
                    raise ValueError(f"{record.descricao}: {item['calculation_error']}")
                if item["quantidade"] <= ZERO:
                    continue
                if item["valor_mercado_brl"] is None:
                    raise ValueError(f"valor histórico de renda fixa ausente para {record.descricao}")
                rf_rows.append(item)
                market_total += _d(item["valor_mercado_brl"])
                cost_total += _d(item["custo_posicao_brl"])
                unrealized_total += _d(item["resultado_nao_realizado_brl"])

            dividends = sum((
                _d(item.valor_liquido_brl) for item in dividends_by_payment
                if item.data_pagamento <= day
            ), ZERO)
            realized += dividends
            from services.provento_service import proventos_receivable_value
            receivables = proventos_receivable_value(proventos, day, fx)
            if not receivables["completo"]:
                raise ValueError("proventos a receber sem imposto confirmado ou câmbio histórico")
            cash_brl = cash_balances["BRL"]
            cash_usd = cash_balances["USD"]
            wealth = market_total + _d(receivables["valor_brl"]) + cash_brl + (cash_usd * fx if fx is not None else ZERO)
            if wealth is None or wealth <= ZERO:
                zero_wealth_months.append(day)
                ignored.append(f"{day:%d/%m/%Y}: patrimônio nulo ou zero; snapshot ignorado.")
                continue
            result_total = market_total + _d(receivables["valor_brl"]) + sales + dividends - purchases
            return_pct = result_total / purchases * Decimal("100") if purchases > ZERO else ZERO
            calculated_months.append({
                "date": day, "positions": position_rows, "rf_positions": rf_rows,
                "market": market_total, "cost": cost_total,
                "realized": realized, "unrealized": unrealized_total,
                "wealth": wealth, "result": result_total, "return_pct": return_pct,
                "purchases": purchases, "sales": sales, "dividends": dividends,
                "proventos_a_receber": _d(receivables["valor_brl"]),
                "cash_brl": cash_brl, "cash_usd": cash_usd, "fx": fx,
            })
        except ValueError as exc:
            message = f"{day:%d/%m/%Y}: {exc}"
            ignored.append(message)
            incomplete_months.append(message)

    if not calculated_months and incomplete_months:
        return {
            "criados": 0, "atualizados": 0, "ignorados": ignored,
            "erros": ["Nenhum mês pôde ser reconstruído com os dados disponíveis."],
            "proventos_criados": dividend_sync.proventos_criados,
            "proventos_atualizados": dividend_sync.proventos_atualizados,
        }

    with get_session() as db:
        # Reload current snapshots to avoid using detached rows from the read phase.
        existing = {row.data_snapshot: row for row in db.scalars(select(PortfolioSnapshot).where(
            PortfolioSnapshot.usuario_id == usuario_id,
        )).all()}
        for month in calculated_months:
            day = month["date"]
            snapshot = existing.get(day)
            was_created = snapshot is None
            if snapshot is None:
                # These columns are NOT NULL. Set them before the first flush;
                # flushing an empty snapshot first sends NULLs to MySQL.
                snapshot = PortfolioSnapshot(
                    usuario_id=usuario_id,
                    data_snapshot=day,
                    patrimonio_brl=month["wealth"],
                    custo_posicoes_brl=month["cost"],
                    resultado_realizado_brl=month["realized"],
                    resultado_nao_realizado_brl=month["unrealized"],
                    resultado_total_brl=month["result"],
                    rentabilidade_pct=month["return_pct"],
                    total_compras_brl=month["purchases"],
                    total_vendas_brl=month["sales"],
                    usd_brl=month["fx"],
                    saldo_caixa_brl=month["cash_brl"],
                    saldo_caixa_usd=month["cash_usd"],
                )
                db.add(snapshot)
                db.flush()
            db.execute(delete(PortfolioSnapshotItem).where(PortfolioSnapshotItem.snapshot_id == snapshot.id))
            db.execute(delete(PortfolioSnapshotRendaFixaItem).where(PortfolioSnapshotRendaFixaItem.snapshot_id == snapshot.id))
            snapshot.capturado_em = _now_sp()
            snapshot.patrimonio_brl = month["wealth"]
            snapshot.custo_posicoes_brl = month["cost"]
            snapshot.resultado_realizado_brl = month["realized"]
            snapshot.resultado_nao_realizado_brl = month["unrealized"]
            snapshot.resultado_total_brl = month["result"]
            snapshot.rentabilidade_pct = month["return_pct"]
            snapshot.total_compras_brl = month["purchases"]
            snapshot.total_vendas_brl = month["sales"]
            snapshot.usd_brl = month["fx"]
            snapshot.saldo_caixa_brl = month["cash_brl"]
            snapshot.saldo_caixa_usd = month["cash_usd"]
            for position in month["positions"]:
                asset = position["asset"]
                db.add(PortfolioSnapshotItem(
                    snapshot_id=snapshot.id, usuario_id=usuario_id, ativo_id=int(asset.id),
                    codigo=asset.codigo, tipo=asset.tipo, moeda=asset.moeda,
                    quantidade=position["quantity"], custo_posicao_brl=position["cost"],
                    custo_medio_original=position["avg_original"],
                    cotacao_original=position["price_original"], cotacao_brl=position["price_brl"],
                    valor_mercado_brl=position["market"],
                    resultado_nao_realizado_brl=position["unrealized"],
                    rentabilidade_pct=(position["unrealized"] / position["cost"] * Decimal("100") if position["cost"] > ZERO else ZERO),
                    peso_carteira_pct=(position["market"] / month["wealth"] * Decimal("100") if month["wealth"] > ZERO else ZERO),
                    variacao_dia_pct=None,
                ))
            for item in month["rf_positions"]:
                record = item["registro"]
                db.add(PortfolioSnapshotRendaFixaItem(
                    snapshot_id=snapshot.id, usuario_id=usuario_id,
                    renda_fixa_id=int(record.id), descricao=record.tesouro_titulo or record.descricao,
                    custo_posicao_brl=_d(item["custo_posicao_brl"]),
                    valor_mercado_brl=_d(item["valor_mercado_brl"]),
                    resultado_nao_realizado_brl=_d(item["resultado_nao_realizado_brl"]),
                    quantidade=_d(item["quantidade"]), preco_unitario=item.get("preco_unitario_atual"),
                    imposto_estimado_brl=item.get("imposto_estimado_brl"),
                ))
            if was_created:
                created += 1
            else:
                updated += 1
        for day in zero_wealth_months:
            zero_snapshot = existing.get(day)
            if zero_snapshot is not None:
                db.execute(delete(PortfolioSnapshotItem).where(PortfolioSnapshotItem.snapshot_id == zero_snapshot.id))
                db.execute(delete(PortfolioSnapshotRendaFixaItem).where(PortfolioSnapshotRendaFixaItem.snapshot_id == zero_snapshot.id))
                db.delete(zero_snapshot)
                removed += 1
        # A complete rebuild establishes one canonical snapshot per month.
        # Keep legacy daily records if any month could not be reconstructed.
        if not incomplete_months and calculated_months:
            month_end_dates = {month["date"] for month in calculated_months}
            legacy_rows = db.scalars(select(PortfolioSnapshot).where(
                PortfolioSnapshot.usuario_id == usuario_id,
            )).all()
            for row in legacy_rows:
                if row.data_snapshot not in month_end_dates:
                    db.execute(delete(PortfolioSnapshotItem).where(PortfolioSnapshotItem.snapshot_id == row.id))
                    db.execute(delete(PortfolioSnapshotRendaFixaItem).where(PortfolioSnapshotRendaFixaItem.snapshot_id == row.id))
                    db.delete(row)
                    removed += 1
        db.commit()

    return {
        "criados": created, "atualizados": updated, "ignorados": ignored,
        "erros": price_errors,
        "removidos": removed,
        "meses_patrimonio_zero": len(zero_wealth_months),
        "proventos_criados": dividend_sync.proventos_criados,
        "proventos_atualizados": dividend_sync.proventos_atualizados,
        "meses_processados": len(calculated_months),
    }


def _persist_rebuild_audit(usuario_id: int, started_at, result: dict[str, object], status: str) -> None:
    with get_session() as db:
        db.add(SnapshotRebuildAudit(
            usuario_id=usuario_id,
            iniciado_em=started_at,
            concluido_em=_now_sp(),
            status=status,
            meses_processados=int(result.get("meses_processados", 0) or 0),
            criados=int(result.get("criados", 0) or 0),
            atualizados=int(result.get("atualizados", 0) or 0),
            removidos=int(result.get("removidos", 0) or 0),
            ignorados_json=json.dumps(result.get("ignorados", []), ensure_ascii=False, default=str),
            erros_json=json.dumps(result.get("erros", []), ensure_ascii=False, default=str),
        ))
        db.commit()


def rebuild_monthly_snapshots(usuario_id: int, *, today: date | None = None) -> dict[str, object]:
    """Run the idempotent rebuild and retain its outcome for portfolio audit."""
    started_at = _now_sp()
    try:
        result = _rebuild_monthly_snapshots(usuario_id, today=today)
    except Exception as exc:
        _persist_rebuild_audit(usuario_id, started_at, {"erros": [str(exc)]}, "FALHA")
        raise

    errors = result.get("erros", []) or []
    ignored = result.get("ignorados", []) or []
    processed = int(result.get("meses_processados", 0) or 0)
    if errors and not processed:
        status = "FALHA"
    elif errors or ignored:
        status = "PARCIAL"
    else:
        status = "CONCLUIDO"
    _persist_rebuild_audit(usuario_id, started_at, result, status)
    return result


def latest_snapshot_rebuild_audit(usuario_id: int) -> dict[str, object] | None:
    with get_session() as db:
        row = db.scalar(select(SnapshotRebuildAudit).where(
            SnapshotRebuildAudit.usuario_id == usuario_id,
        ).order_by(desc(SnapshotRebuildAudit.id)).limit(1))
        if row is None:
            return None
        return _audit_row(row)


def _audit_row(row: SnapshotRebuildAudit) -> dict[str, object]:
    return {
        "iniciado_em": row.iniciado_em,
        "concluido_em": row.concluido_em,
        "status": row.status,
        "meses_processados": row.meses_processados,
        "criados": row.criados,
        "atualizados": row.atualizados,
        "removidos": row.removidos,
        "ignorados": json.loads(row.ignorados_json or "[]"),
        "erros": json.loads(row.erros_json or "[]"),
    }


def list_snapshot_rebuild_audits(usuario_id: int, limit: int = 10) -> list[dict[str, object]]:
    with get_session() as db:
        rows = db.scalars(select(SnapshotRebuildAudit).where(
            SnapshotRebuildAudit.usuario_id == usuario_id,
        ).order_by(desc(SnapshotRebuildAudit.id)).limit(limit)).all()
        return [_audit_row(row) for row in rows]
