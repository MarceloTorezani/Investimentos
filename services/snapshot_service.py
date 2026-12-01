from datetime import date, datetime
from decimal import Decimal
from zoneinfo import ZoneInfo

from sqlalchemy import delete, desc, select
from sqlalchemy.orm import joinedload

from config.database import get_session
from database.cash_models import CashMovement
from database.corporate_action_models import CorporateAction
from database.investment_models import Operacao
from database.proventos_models import Provento
from database.snapshot_models import PortfolioSnapshot, PortfolioSnapshotItem
from database.fixed_income_models import PortfolioSnapshotRendaFixaItem, RendaFixaMovimentacao
from services.cash_service import SYSTEM_ORIGINS
from services.fixed_income_service import _realized_result
from services.corporate_action_math import apply_corporate_action, ordered_history

ZERO = Decimal("0")


def _d(value) -> Decimal:
    return Decimal(str(value)) if value is not None else ZERO


def _now_sp() -> datetime:
    return datetime.now(ZoneInfo("America/Sao_Paulo")).replace(tzinfo=None)


def save_daily_snapshot(
    usuario_id: int, portfolio: dict, force: bool = False,
    snapshot_date: date | None = None,
) -> tuple[bool, str]:
    """Cria ou atualiza um snapshot na data informada, se houver cotações completas."""
    positions = portfolio.get("posicoes", [])
    rf_positions = portfolio.get("renda_fixa_posicoes", [])
    if not positions and not rf_positions and not portfolio.get("saldo_caixa_brl") and not portfolio.get("saldo_caixa_usd"):
        if portfolio.get("renda_fixa_erros"):
            return False, "Snapshot não salvo porque falta avaliação de renda fixa: " + "; ".join(portfolio["renda_fixa_erros"])
        return False, "Carteira sem posições ou saldo em caixa."

    unavailable = [p["codigo"] for p in positions if p.get("valor_mercado_brl") is None]
    if unavailable or ((any(p.get("moeda") == "USD" for p in positions) or portfolio.get("saldo_caixa_usd")) and portfolio.get("usd_brl") is None):
        return False, "Snapshot não salvo porque existem cotações indisponíveis: " + ", ".join(unavailable or ["USD/BRL"])
    rf_errors = portfolio.get("renda_fixa_erros", [])
    if rf_errors:
        return False, "Snapshot não salvo porque falta avaliação de renda fixa: " + "; ".join(rf_errors)
    if portfolio.get("patrimonio_brl") is None:
        return False, "Snapshot não salvo porque o patrimônio total não pôde ser calculado."

    now = _now_sp()
    snapshot_date = snapshot_date or now.date()

    with get_session() as db:
        snapshot = db.scalar(
            select(PortfolioSnapshot).where(
                PortfolioSnapshot.usuario_id == usuario_id,
                PortfolioSnapshot.data_snapshot == snapshot_date,
            )
        )

        if snapshot is not None and not force:
            return False, "Snapshot do dia já registrado."

        if snapshot is None:
            snapshot = PortfolioSnapshot(
                usuario_id=usuario_id,
                data_snapshot=snapshot_date,
                patrimonio_brl=_d(portfolio["patrimonio_brl"]),
                custo_posicoes_brl=_d(portfolio["total_custo_brl"]),
                resultado_realizado_brl=_d(portfolio["resultado_realizado_brl"]),
                resultado_nao_realizado_brl=_d(portfolio["resultado_nao_realizado_brl"]),
                resultado_total_brl=_d(portfolio["resultado_total_brl"]),
                rentabilidade_pct=_d(portfolio["rentabilidade_total_pct"]),
                total_compras_brl=_d(portfolio["total_compras_brl"]),
                total_vendas_brl=_d(portfolio["total_vendas_brl"]),
                usd_brl=portfolio.get("usd_brl"),
                saldo_caixa_brl=_d(portfolio.get("saldo_caixa_brl")),
                saldo_caixa_usd=_d(portfolio.get("saldo_caixa_usd")),
            )
            db.add(snapshot)
            db.flush()
        else:
            snapshot.capturado_em = now
            snapshot.patrimonio_brl = _d(portfolio["patrimonio_brl"])
            snapshot.custo_posicoes_brl = _d(portfolio["total_custo_brl"])
            snapshot.resultado_realizado_brl = _d(portfolio["resultado_realizado_brl"])
            snapshot.resultado_nao_realizado_brl = _d(portfolio["resultado_nao_realizado_brl"])
            snapshot.resultado_total_brl = _d(portfolio["resultado_total_brl"])
            snapshot.rentabilidade_pct = _d(portfolio["rentabilidade_total_pct"])
            snapshot.total_compras_brl = _d(portfolio["total_compras_brl"])
            snapshot.total_vendas_brl = _d(portfolio["total_vendas_brl"])
            snapshot.usd_brl = portfolio.get("usd_brl")
            snapshot.saldo_caixa_brl = _d(portfolio.get("saldo_caixa_brl"))
            snapshot.saldo_caixa_usd = _d(portfolio.get("saldo_caixa_usd"))
            db.query(PortfolioSnapshotItem).filter(PortfolioSnapshotItem.snapshot_id == snapshot.id).delete(
                synchronize_session=False
            )
            db.query(PortfolioSnapshotRendaFixaItem).filter(PortfolioSnapshotRendaFixaItem.snapshot_id == snapshot.id).delete(
                synchronize_session=False
            )

        for p in positions:
            db.add(
                PortfolioSnapshotItem(
                    snapshot_id=snapshot.id,
                    usuario_id=usuario_id,
                    ativo_id=int(p["ativo_id"]),
                    codigo=p["codigo"],
                    tipo=p["tipo"],
                    moeda=p["moeda"],
                    quantidade=_d(p["quantidade"]),
                    custo_posicao_brl=_d(p["custo_posicao_brl"]),
                    custo_medio_original=_d(p["custo_medio_unitario_original"]),
                    cotacao_original=p.get("cotacao_atual_original"),
                    cotacao_brl=p.get("cotacao_atual_brl"),
                    valor_mercado_brl=_d(p["valor_mercado_brl"]),
                    resultado_nao_realizado_brl=_d(p["resultado_nao_realizado_brl"]),
                    rentabilidade_pct=p.get("rentabilidade_pct"),
                    peso_carteira_pct=_d(p.get("peso_carteira")),
                    variacao_dia_pct=p.get("variacao_dia_pct"),
                )
            )

        for p in rf_positions:
            db.add(PortfolioSnapshotRendaFixaItem(
                snapshot_id=snapshot.id, usuario_id=usuario_id,
                renda_fixa_id=int(p["renda_fixa_id"]), descricao=p["codigo"],
                custo_posicao_brl=_d(p["custo_posicao_brl"]),
                valor_mercado_brl=_d(p["valor_mercado_brl"]),
                resultado_nao_realizado_brl=_d(p["resultado_nao_realizado_brl"]),
                quantidade=_d(p.get("quantidade")),
                preco_unitario=_d(p.get("preco_unitario_atual")),
                imposto_estimado_brl=_d(p.get("imposto_estimado_brl")),
            ))

        db.commit()

    return True, f"Snapshot de {snapshot_date:%d/%m/%Y} salvo com sucesso."


def list_snapshots(usuario_id: int, limit: int = 365) -> list[PortfolioSnapshot]:
    with get_session() as db:
        rows = db.scalars(
            select(PortfolioSnapshot)
            .where(PortfolioSnapshot.usuario_id == usuario_id)
            .order_by(desc(PortfolioSnapshot.data_snapshot))
            .limit(limit)
        ).all()
        return list(reversed(rows))


def get_snapshot_items(usuario_id: int, snapshot_id: int) -> list[PortfolioSnapshotItem]:
    with get_session() as db:
        return db.scalars(
            select(PortfolioSnapshotItem)
            .where(
                PortfolioSnapshotItem.usuario_id == usuario_id,
                PortfolioSnapshotItem.snapshot_id == snapshot_id,
            )
            .order_by(PortfolioSnapshotItem.codigo.asc())
        ).all()


def _states_as_of(operations: list[Operacao], as_of: date, actions: list[CorporateAction] | None = None) -> tuple[dict[int, dict], Decimal, Decimal, Decimal]:
    states: dict[int, dict] = {}
    total_purchases = ZERO
    total_sales = ZERO
    realized = ZERO
    operations_by_asset: dict[int, list[Operacao]] = {}
    for op in operations:
        if op.data_operacao <= as_of:
            operations_by_asset.setdefault(int(op.ativo_id), []).append(op)
    actions_by_asset: dict[int, list[CorporateAction]] = {}
    for action in actions or []:
        if action.data_evento <= as_of:
            actions_by_asset.setdefault(int(action.ativo_id), []).append(action)
    for asset_id, asset_operations in operations_by_asset.items():
        state = {"asset": asset_operations[0].ativo, "quantity": ZERO, "cost": ZERO, "cost_original": ZERO}
        states[asset_id] = state
        for _, _, _, entry_type, entry, bonus_entitlement in ordered_history(asset_operations, actions_by_asset.get(asset_id, []), as_of):
            if entry_type == "ACTION":
                apply_corporate_action(state, entry, bonus_entitlement)
                continue
            op = entry
            fx = _d(op.cambio_brl) or Decimal("1")
            total_brl = _d(op.valor_total) * fx
            quantity = _d(op.quantidade)
            if op.tipo == "COMPRA":
                state["quantity"] += quantity
                state["cost"] += total_brl
                state["cost_original"] += _d(op.valor_total)
                total_purchases += total_brl
            else:
                total_sales += total_brl
                if state["quantity"] <= ZERO or quantity > state["quantity"]:
                    raise ValueError(f"Histórico inconsistente para {op.ativo.codigo} em {op.data_operacao:%d/%m/%Y}.")
                unit_cost = state["cost"] / state["quantity"]
                sold_cost = unit_cost * quantity
                realized += total_brl - sold_cost
                state["quantity"] -= quantity
                state["cost"] -= sold_cost
                state["cost_original"] -= state["cost_original"] / (state["quantity"] + quantity) * quantity
    return states, total_purchases, total_sales, realized


def recalculate_snapshots(usuario_id: int) -> dict[str, object]:
    """Recalculate stored snapshots after operation edits, using their saved market quotes."""
    updated = 0
    skipped: list[str] = []
    with get_session() as db:
        snapshots = db.scalars(select(PortfolioSnapshot).where(
            PortfolioSnapshot.usuario_id == usuario_id,
        ).order_by(PortfolioSnapshot.data_snapshot.asc())).all()
        operations = db.scalars(select(Operacao).options(joinedload(Operacao.ativo)).where(
            Operacao.usuario_id == usuario_id,
        ).order_by(Operacao.data_operacao.asc(), Operacao.id.asc())).all()
        asset_ids = sorted({int(op.ativo_id) for op in operations})
        actions = db.scalars(select(CorporateAction).where(
            CorporateAction.ativo_id.in_(asset_ids),
        ).order_by(CorporateAction.data_evento.asc(), CorporateAction.id.asc())).all() if asset_ids else []
        proventos = db.scalars(select(Provento).where(
            Provento.usuario_id == usuario_id,
            Provento.status == "PAGO",
            Provento.imposto_confirmado.is_(True),
            Provento.valor_liquido_brl.is_not(None),
            Provento.data_pagamento.is_not(None),
        ).order_by(Provento.data_pagamento.asc(), Provento.id.asc())).all()
        renda_fixa_movs = db.scalars(select(RendaFixaMovimentacao).where(
            RendaFixaMovimentacao.usuario_id == usuario_id,
        ).order_by(RendaFixaMovimentacao.data_movimentacao.asc(), RendaFixaMovimentacao.id.asc())).all()
        movements = db.scalars(select(CashMovement).where(
            CashMovement.usuario_id == usuario_id,
            CashMovement.origem_tipo.in_(SYSTEM_ORIGINS),
        ).order_by(CashMovement.data_movimentacao.asc(), CashMovement.id.asc())).all()

        for snapshot in snapshots:
            try:
                states, purchases, sales, realized = _states_as_of(operations, snapshot.data_snapshot, actions)
                old_items = db.scalars(select(PortfolioSnapshotItem).where(
                    PortfolioSnapshotItem.usuario_id == usuario_id,
                    PortfolioSnapshotItem.snapshot_id == snapshot.id,
                )).all()
                old_rf_items = db.scalars(select(PortfolioSnapshotRendaFixaItem).where(
                    PortfolioSnapshotRendaFixaItem.usuario_id == usuario_id,
                    PortfolioSnapshotRendaFixaItem.snapshot_id == snapshot.id,
                )).all()
                quote_by_asset = {int(item.ativo_id): item for item in old_items}
                balances = {"BRL": ZERO, "USD": ZERO}
                for movement in movements:
                    if movement.data_movimentacao > snapshot.data_snapshot:
                        break
                    balances[movement.moeda] = balances.get(movement.moeda, ZERO) + _d(movement.valor)

                fx_snapshot = _d(snapshot.usd_brl) if snapshot.usd_brl is not None else None
                if balances["USD"] != ZERO and not fx_snapshot:
                    raise ValueError("snapshot sem câmbio para converter o caixa em USD")

                positions = []
                market_total = ZERO
                cost_total = ZERO
                unrealized_total = ZERO
                for asset_id, state in states.items():
                    quantity = state["quantity"]
                    if quantity <= ZERO:
                        continue
                    old = quote_by_asset.get(asset_id)
                    if old is None:
                        raise ValueError(f"cotação histórica ausente para {state['asset'].codigo}")
                    asset = state["asset"]
                    price_original = _d(old.cotacao_original) if old.cotacao_original is not None else None
                    price_brl = _d(old.cotacao_brl) if old.cotacao_brl is not None else None
                    if price_brl is None and asset.moeda == "BRL" and price_original is not None:
                        price_brl = price_original
                    if price_brl is None and asset.moeda == "USD" and price_original is not None and fx_snapshot:
                        price_brl = price_original * fx_snapshot
                    if price_brl is None:
                        raise ValueError(f"cotação histórica incompleta para {asset.codigo}")
                    market_value = quantity * price_brl
                    cost = state["cost"]
                    unrealized = market_value - cost
                    average_original = state["cost_original"] / quantity
                    positions.append((
                        asset, quantity, cost, market_value, unrealized, average_original,
                        price_brl, price_original, old.variacao_dia_pct,
                    ))
                    market_total += market_value
                    cost_total += cost
                    unrealized_total += unrealized

                rf_movements_as_of = [m for m in renda_fixa_movs if m.data_movimentacao <= snapshot.data_snapshot]
                realized += _realized_result(rf_movements_as_of)
                purchases += sum((_d(m.valor) for m in rf_movements_as_of if m.tipo == "APLICACAO"), ZERO)
                sales += sum((_d(m.valor) for m in rf_movements_as_of if m.tipo in {"RESGATE", "JUROS", "AMORTIZACAO"}), ZERO)
                sales -= sum((_d(m.valor) for m in rf_movements_as_of if m.tipo == "IMPOSTO"), ZERO)
                rf_net_by_id: dict[int, Decimal] = {}
                for movement in rf_movements_as_of:
                    if movement.tipo in {"APLICACAO", "RESGATE", "AMORTIZACAO"}:
                        sign = Decimal("1") if movement.tipo == "APLICACAO" else Decimal("-1")
                        movement_units = _d(movement.quantidade) if movement.quantidade is not None else (Decimal("1") if movement.tipo == "APLICACAO" else ZERO)
                        rf_net_by_id[int(movement.renda_fixa_id)] = rf_net_by_id.get(int(movement.renda_fixa_id), ZERO) + sign * movement_units
                saved_rf_ids = {int(item.renda_fixa_id) for item in old_rf_items}
                missing_rf = [item_id for item_id, net_value in rf_net_by_id.items() if net_value > ZERO and item_id not in saved_rf_ids]
                if missing_rf:
                    raise ValueError("valor histórico de renda fixa não salvo para uma aplicação ativa")
                for old_rf in old_rf_items:
                    market_value = _d(old_rf.valor_mercado_brl)
                    cost = _d(old_rf.custo_posicao_brl)
                    market_total += market_value
                    cost_total += cost
                    unrealized_total += market_value - cost

                cash_value = balances["BRL"] + balances["USD"] * fx_snapshot if fx_snapshot else balances["BRL"]
                wealth = market_total + cash_value
                dividends = sum((
                    _d(provento.valor_liquido_brl)
                    for provento in proventos
                    if provento.data_pagamento <= snapshot.data_snapshot
                ), ZERO)
                result_total = market_total + sales + dividends - purchases
                return_pct = result_total / purchases * Decimal("100") if purchases > ZERO else ZERO

                db.execute(delete(PortfolioSnapshotItem).where(
                    PortfolioSnapshotItem.snapshot_id == snapshot.id,
                ))
                db.execute(delete(PortfolioSnapshotRendaFixaItem).where(
                    PortfolioSnapshotRendaFixaItem.snapshot_id == snapshot.id,
                ))
                db.flush()
                for asset, quantity, cost, market_value, unrealized, average_original, price_brl, price_original, day_change in positions:
                    db.add(PortfolioSnapshotItem(
                        snapshot_id=snapshot.id, usuario_id=usuario_id, ativo_id=int(asset.id),
                        codigo=asset.codigo, tipo=asset.tipo, moeda=asset.moeda,
                        quantidade=quantity, custo_posicao_brl=cost,
                        custo_medio_original=average_original,
                        cotacao_original=price_original, cotacao_brl=price_brl,
                        valor_mercado_brl=market_value, resultado_nao_realizado_brl=unrealized,
                        rentabilidade_pct=(unrealized / cost * Decimal("100") if cost > ZERO else ZERO),
                        peso_carteira_pct=(market_value / wealth * Decimal("100") if wealth > ZERO else ZERO),
                        variacao_dia_pct=day_change,
                    ))
                for old_rf in old_rf_items:
                    db.add(PortfolioSnapshotRendaFixaItem(
                        snapshot_id=snapshot.id, usuario_id=usuario_id,
                        renda_fixa_id=int(old_rf.renda_fixa_id), descricao=old_rf.descricao,
                        custo_posicao_brl=_d(old_rf.custo_posicao_brl),
                        valor_mercado_brl=_d(old_rf.valor_mercado_brl),
                        resultado_nao_realizado_brl=_d(old_rf.valor_mercado_brl) - _d(old_rf.custo_posicao_brl),
                        quantidade=old_rf.quantidade,
                        preco_unitario=old_rf.preco_unitario,
                        imposto_estimado_brl=old_rf.imposto_estimado_brl,
                    ))
                snapshot.patrimonio_brl = wealth
                snapshot.custo_posicoes_brl = cost_total
                snapshot.resultado_realizado_brl = realized
                snapshot.resultado_nao_realizado_brl = unrealized_total
                snapshot.resultado_total_brl = result_total
                snapshot.rentabilidade_pct = return_pct
                snapshot.total_compras_brl = purchases
                snapshot.total_vendas_brl = sales
                snapshot.saldo_caixa_brl = balances["BRL"]
                snapshot.saldo_caixa_usd = balances["USD"]
                snapshot.capturado_em = _now_sp()
                updated += 1
            except ValueError as exc:
                skipped.append(f"{snapshot.data_snapshot:%d/%m/%Y}: {exc}")
        db.commit()

    return {"atualizados": updated, "ignorados": skipped}
