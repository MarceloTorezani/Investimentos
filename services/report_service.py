from collections import defaultdict
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import joinedload

from config.database import get_session
from database.corporate_action_models import CorporateAction
from database.fixed_income_models import PortfolioSnapshotRendaFixaItem, RendaFixa, RendaFixaMovimentacao
from database.investment_models import Operacao
from database.proventos_models import Provento, ReinvestimentoProvento
from database.snapshot_models import PortfolioSnapshot, PortfolioSnapshotItem
from services.corporate_action_math import apply_corporate_action, ordered_history, quantity_after_history
from services.inflation_service import (
    equity_costs_corrected_by_ipca,
    fetch_ipca,
    fixed_income_cost_corrected_by_ipca,
    ipca_factor_between_months,
    latest_ipca_competence,
    month_end,
    rate_map,
)
from services.provento_service import proventos_receivable_value

ZERO = Decimal("0")
ASSET_LABELS = {
    "ACAO": "Ação nacional",
    "FII": "FII",
    "BDR": "BDR",
    "STOCK": "Stock",
    "ETF": "ETF internacional",
}


def _d(value) -> Decimal:
    return Decimal(str(value)) if value is not None else ZERO


def _asset_label(asset) -> str:
    return ASSET_LABELS.get(asset.tipo, asset.tipo or "Outro")


def _snapshot_asset_class(asset_type: str) -> str:
    return ASSET_LABELS.get(asset_type, asset_type or "Outro")


def _matches_report_filter(asset_class: str, asset_name: str, asset_filter: str, asset_code: str | None) -> bool:
    return (asset_filter == "Todas" or asset_class == asset_filter) and (
        asset_code is None or asset_name == asset_code
    )


def _receivable_brl(item: Provento, reference_date: date, usd_brl: Decimal | None) -> Decimal | None:
    if item.data_com is None or item.data_com >= reference_date:
        return ZERO
    already_paid = item.status == "PAGO" and item.data_pagamento is not None and item.data_pagamento <= reference_date
    if already_paid:
        return ZERO
    if not item.imposto_confirmado:
        return None
    amount = _d(item.valor_liquido)
    if item.moeda == "USD":
        return amount * usd_brl if usd_brl is not None and usd_brl > ZERO else None
    return amount


def _dietz_interval(
    begin_value: Decimal, end_value: Decimal, flows: list[tuple[date, Decimal]], start: date, end: date,
) -> Decimal | None:
    if begin_value <= ZERO or end <= start:
        return None
    duration = Decimal((end - start).days)
    total_flow = weighted_flow = ZERO
    for flow_date, amount in flows:
        total_flow += amount
        weight = Decimal(max(0, min((end - flow_date).days, (end - start).days))) / duration
        weighted_flow += amount * weight
    denominator = begin_value + weighted_flow
    if denominator <= ZERO:
        return None
    result = (end_value - begin_value - total_flow) / denominator
    return result if result > Decimal("-1") else None


def report_asset_options(usuario_id: int, asset_filter: str = "Todas") -> list[str]:
    """List the user's assets for the selected report class."""
    with get_session() as db:
        operations = db.scalars(select(Operacao).options(joinedload(Operacao.ativo)).where(
            Operacao.usuario_id == usuario_id,
        )).all()
        fixed = db.scalars(select(RendaFixa).where(RendaFixa.usuario_id == usuario_id)).all()
    options = {
        op.ativo.codigo for op in operations
        if asset_filter in {"Todas", _asset_label(op.ativo)}
    }
    if asset_filter in {"Todas", "Renda fixa"}:
        options.update(record.tesouro_titulo or record.descricao for record in fixed)
    return sorted(options, key=str.casefold)


def _in_period(day: date | None, start: date, end: date) -> bool:
    return day is not None and start <= day <= end


def _realized_equity_by_operation(operations: list, actions: list, end_date: date) -> tuple[dict[int, Decimal | None], set[int]]:
    by_asset = defaultdict(list)
    actions_by_asset = defaultdict(list)
    for operation in operations:
        by_asset[int(operation.ativo_id)].append(operation)
    for action in actions:
        actions_by_asset[int(action.ativo_id)].append(action)

    realized = {}
    fiscal_basis_pending = set()
    for asset_id, asset_ops in by_asset.items():
        state = {"quantity": ZERO, "cost": ZERO, "cost_original": ZERO, "bonificacao_custo_pendente": False}
        for _, _, _, entry_type, entry, bonus_entitlement in ordered_history(
            asset_ops, actions_by_asset.get(asset_id, []), end_date
        ):
            if entry_type == "ACTION":
                apply_corporate_action(state, entry, bonus_entitlement)
                continue
            quantity = _d(entry.quantidade)
            fx = _d(entry.cambio_brl) or Decimal("1")
            transaction_value = _d(entry.valor_total) * fx
            if entry.tipo == "COMPRA":
                state["quantity"] += quantity
                state["cost"] += transaction_value
                state["cost_original"] += _d(entry.valor_total)
                continue

            if state["quantity"] <= ZERO or quantity > state["quantity"]:
                realized[int(entry.id)] = None
                fiscal_basis_pending.add(int(entry.id))
                state["quantity"] -= quantity
                state["cost"] = ZERO
                state["cost_original"] = ZERO
                continue

            unit_cost = state["cost"] / state["quantity"]
            sold_cost = unit_cost * quantity
            realized[int(entry.id)] = transaction_value - sold_cost
            if state.get("bonificacao_custo_pendente"):
                fiscal_basis_pending.add(int(entry.id))
            state["quantity"] -= quantity
            state["cost"] -= sold_cost
            original_unit_cost = state["cost_original"] / (state["quantity"] + quantity)
            state["cost_original"] -= original_unit_cost * quantity
    return realized, fiscal_basis_pending


def _realized_fixed_income_by_movement(movements: list) -> dict[int, Decimal]:
    lots_by_record = defaultdict(list)
    result = {}
    for movement in movements:
        lots = lots_by_record[int(movement.renda_fixa_id)]
        amount = _d(movement.valor)
        realized = ZERO
        if movement.tipo == "APLICACAO":
            quantity = _d(movement.quantidade) if movement.quantidade is not None else Decimal("1")
            quantity = quantity or Decimal("1")
            price = _d(movement.preco_unitario) if movement.preco_unitario is not None else amount / quantity
            lots.append({"quantity": quantity, "price": price})
        elif movement.tipo == "JUROS":
            realized = amount
        elif movement.tipo == "IMPOSTO":
            realized = -amount
        elif movement.tipo in {"RESGATE", "AMORTIZACAO"}:
            remaining = _d(movement.quantidade)
            basis = ZERO
            for lot in lots:
                removed = min(lot["quantity"], remaining)
                lot["quantity"] -= removed
                remaining -= removed
                basis += removed * lot["price"]
                if remaining <= ZERO:
                    break
            realized = amount - basis
        result[int(movement.id)] = realized
    return result


def build_investment_report(
    usuario_id: int, start: date, end: date, asset_filter: str = "Todas",
    asset_code: str | None = None, provento_date_basis: str = "Pagamento",
) -> dict[str, list[dict]]:
    """Build user-scoped reporting rows; tax values mirror the amounts stored in the app."""
    with get_session() as db:
        operations = db.scalars(select(Operacao).options(joinedload(Operacao.ativo)).where(
            Operacao.usuario_id == usuario_id,
            Operacao.data_operacao <= end,
        ).order_by(Operacao.data_operacao, Operacao.id)).all()
        asset_ids = sorted({int(op.ativo_id) for op in operations})
        actions = db.scalars(select(CorporateAction).where(
            CorporateAction.ativo_id.in_(asset_ids),
            CorporateAction.data_evento <= end,
        ).order_by(CorporateAction.data_evento, CorporateAction.id)).all() if asset_ids else []
        proventos = db.scalars(select(Provento).options(joinedload(Provento.ativo)).where(
            Provento.usuario_id == usuario_id,
        ).order_by(Provento.data_pagamento, Provento.id)).all()
        reinvestments = db.scalars(select(ReinvestimentoProvento).where(
            ReinvestimentoProvento.usuario_id == usuario_id,
        )).all()
        rf_records = db.scalars(select(RendaFixa).where(
            RendaFixa.usuario_id == usuario_id,
        ).order_by(RendaFixa.data_aplicacao, RendaFixa.id)).all()
        rf_movements = db.scalars(select(RendaFixaMovimentacao).where(
            RendaFixaMovimentacao.usuario_id == usuario_id,
            RendaFixaMovimentacao.data_movimentacao <= end,
        ).order_by(RendaFixaMovimentacao.data_movimentacao, RendaFixaMovimentacao.id)).all()
        snapshots = db.scalars(select(PortfolioSnapshot).where(
            PortfolioSnapshot.usuario_id == usuario_id,
            PortfolioSnapshot.data_snapshot <= end,
        ).order_by(PortfolioSnapshot.data_snapshot)).all()
        snapshot_ids = [int(snapshot.id) for snapshot in snapshots]
        snapshot_equity_items = db.scalars(select(PortfolioSnapshotItem).where(
            PortfolioSnapshotItem.usuario_id == usuario_id,
            PortfolioSnapshotItem.snapshot_id.in_(snapshot_ids),
        )).all() if snapshot_ids else []
        snapshot_fixed_items = db.scalars(select(PortfolioSnapshotRendaFixaItem).where(
            PortfolioSnapshotRendaFixaItem.usuario_id == usuario_id,
            PortfolioSnapshotRendaFixaItem.snapshot_id.in_(snapshot_ids),
        )).all() if snapshot_ids else []

    record_by_id = {int(record.id): record for record in rf_records}
    reinvested_by_provento = defaultdict(lambda: ZERO)
    for reinvestment in reinvestments:
        reinvested_by_provento[int(reinvestment.provento_id)] += _d(reinvestment.valor_reinvestido)
    operations_result, pending_basis = _realized_equity_by_operation(operations, actions, end)
    rf_result = _realized_fixed_income_by_movement(rf_movements)
    operations_by_asset = defaultdict(list)
    actions_by_asset = defaultdict(list)
    for operation in operations:
        operations_by_asset[int(operation.ativo_id)].append(operation)
    for action in actions:
        actions_by_asset[int(action.ativo_id)].append(action)
    selected_operations = [
        op for op in operations
        if _in_period(op.data_operacao, start, end)
        and (asset_filter == "Todas" or _asset_label(op.ativo) == asset_filter)
        and (asset_code is None or op.ativo.codigo == asset_code)
    ]
    operation_rows = []
    pending_rows = []
    for op in selected_operations:
        fx = _d(op.cambio_brl) or Decimal("1")
        total_brl = _d(op.valor_total) * fx
        realized = operations_result.get(int(op.id)) if op.tipo == "VENDA" else None
        basis_status = "Não aplicável" if op.tipo == "COMPRA" else (
            "Conferir custo fiscal: bonificação sem custo" if int(op.id) in pending_basis else
            "Custo médio calculado" if realized is not None else "Conferir histórico de posição"
        )
        operation_rows.append({
            "Data": op.data_operacao,
            "Classe": _asset_label(op.ativo),
            "Ativo": op.ativo.codigo,
            "Operação": op.tipo,
            "Moeda": op.moeda,
            "Quantidade": float(_d(op.quantidade)),
            "Preço unitário (moeda original)": float(_d(op.preco_unitario)),
            "Valor bruto (moeda original)": float(_d(op.valor_bruto)),
            "Taxas (moeda original)": float(_d(op.taxas)),
            "Total (moeda original)": float(_d(op.valor_total)),
            "Câmbio BRL": float(fx),
            "Total (BRL)": float(total_brl),
            "Resultado realizado estimado (BRL)": float(realized) if realized is not None else None,
            "Conferência da base": basis_status,
        })
        if op.tipo == "VENDA" and (realized is None or int(op.id) in pending_basis):
            pending_rows.append({
                "Data": op.data_operacao, "Classe": _asset_label(op.ativo), "Ativo": op.ativo.codigo,
                "Pendência": basis_status, "Origem": "Venda",
            })

    current_usd_brl = None
    if any(item.moeda == "USD" and item.status != "PAGO" for item in proventos):
        try:
            from services.quote_service import get_currency_usd_brl

            current_usd_brl = get_currency_usd_brl()
        except Exception:
            current_usd_brl = None

    provento_rows = []
    for item in proventos:
        asset_class = _asset_label(item.ativo)
        if (asset_filter != "Todas" and asset_class != asset_filter) or (
            asset_code is not None and item.ativo.codigo != asset_code
        ):
            continue
        event_date = item.data_ex if provento_date_basis == "Data EX" else item.data_pagamento
        if not _in_period(event_date, start, end):
            continue
        fx = _d(item.cambio_brl) if item.cambio_brl is not None else None
        if item.moeda == "USD" and item.status != "PAGO":
            fx = current_usd_brl
        gross_brl = _d(item.valor_bruto_brl) if item.valor_bruto_brl is not None else None
        tax_brl = _d(item.imposto_brl) if item.imposto_brl is not None else None
        net_brl = _d(item.valor_liquido_brl) if item.valor_liquido_brl is not None else None
        if item.moeda == "USD" and item.status != "PAGO" and fx is not None:
            gross_brl = _d(item.valor_bruto) * fx
            tax_brl = _d(item.imposto) * fx if item.imposto_confirmado else None
            net_brl = _d(item.valor_liquido) * fx if item.imposto_confirmado else None
        elif item.moeda != "USD":
            gross_brl = _d(item.valor_bruto) if gross_brl is None else gross_brl
            tax_brl = _d(item.imposto) if tax_brl is None and item.imposto_confirmado else tax_brl
            net_brl = _d(item.valor_liquido) if net_brl is None and item.imposto_confirmado else net_brl
        provento_rows.append({
            "Data": event_date,
            "Pagamento": item.data_pagamento,
            "Data COM": item.data_com,
            "Data EX": item.data_ex,
            "Classe": asset_class,
            "Ativo": item.ativo.codigo,
            "Tipo": item.tipo,
            "Status": item.status,
            "Moeda": item.moeda,
            "Bruto (moeda original)": float(_d(item.valor_bruto)),
            "Imposto (moeda original)": float(_d(item.imposto)),
            "Líquido (moeda original)": float(_d(item.valor_liquido)),
            "Câmbio BRL": float(fx) if fx is not None else None,
            "Bruto (BRL)": float(gross_brl) if gross_brl is not None else None,
            "Imposto (BRL)": float(tax_brl) if tax_brl is not None else None,
            "Líquido (BRL)": float(net_brl) if net_brl is not None else None,
            "Reinvestido registrado (BRL)": float(reinvested_by_provento[int(item.id)]),
            "Imposto confirmado": "Sim" if item.imposto_confirmado else "Não",
            "Origem": item.origem,
        })

    fixed_rows = []
    for movement in rf_movements:
        if not _in_period(movement.data_movimentacao, start, end):
            continue
        record = record_by_id.get(int(movement.renda_fixa_id))
        title = (record.tesouro_titulo or record.descricao) if record else ""
        if record is None or not _matches_report_filter("Renda fixa", title, asset_filter, asset_code):
            continue
        fixed_rows.append({
            "Data": movement.data_movimentacao,
            "Classe": "Renda fixa",
            "Produto": record.produto,
            "Título": record.tesouro_titulo or record.descricao,
            "Indexador": record.indexador,
            "Movimentação": movement.tipo,
            "Quantidade": float(_d(movement.quantidade)) if movement.quantidade is not None else None,
            "Preço unitário (R$)": float(_d(movement.preco_unitario)) if movement.preco_unitario is not None else None,
            "Valor (R$)": float(_d(movement.valor)),
            "Resultado realizado registrado (R$)": float(rf_result.get(int(movement.id), ZERO)),
        })

    equity_by_snapshot = defaultdict(list)
    for item in snapshot_equity_items:
        equity_by_snapshot[int(item.snapshot_id)].append(item)
    fixed_by_snapshot = defaultdict(list)
    for item in snapshot_fixed_items:
        fixed_by_snapshot[int(item.snapshot_id)].append(item)

    received_proventos = [
        item for item in proventos
        if item.status == "PAGO" and item.imposto_confirmado and item.data_pagamento is not None
        and item.valor_liquido_brl is not None
        and _matches_report_filter(_asset_label(item.ativo), item.ativo.codigo, asset_filter, asset_code)
    ]
    selected_operations_all = [
        op for op in operations
        if _matches_report_filter(_asset_label(op.ativo), op.ativo.codigo, asset_filter, asset_code)
    ]
    selected_fixed_movements = [
        movement for movement in rf_movements
        if (record := record_by_id.get(int(movement.renda_fixa_id))) is not None
        and _matches_report_filter("Renda fixa", record.tesouro_titulo or record.descricao, asset_filter, asset_code)
    ]

    all_snapshot_rows = []
    previous_snapshot = None
    previous_value = None
    for snapshot in snapshots:
        snapshot_id = int(snapshot.id)
        fx_snapshot = _d(snapshot.usd_brl) if snapshot.usd_brl is not None else None
        selected_equity_items = [
            row for row in equity_by_snapshot.get(snapshot_id, [])
            if _matches_report_filter(_snapshot_asset_class(row.tipo), row.codigo, asset_filter, asset_code)
        ]
        selected_fixed_items = [
            row for row in fixed_by_snapshot.get(snapshot_id, [])
            if (record := record_by_id.get(int(row.renda_fixa_id))) is not None
            and _matches_report_filter("Renda fixa", record.tesouro_titulo or record.descricao, asset_filter, asset_code)
        ]
        position_market = sum((_d(row.valor_mercado_brl) for row in selected_equity_items), ZERO)
        position_market += sum((_d(row.valor_mercado_brl) for row in selected_fixed_items), ZERO)
        cost = sum((_d(row.custo_posicao_brl) for row in selected_equity_items), ZERO)
        cost += sum((_d(row.custo_posicao_brl) for row in selected_fixed_items), ZERO)

        selected_receivables = ZERO
        receivables_complete = True
        for provento in proventos:
            if not _matches_report_filter(_asset_label(provento.ativo), provento.ativo.codigo, asset_filter, asset_code):
                continue
            amount = _receivable_brl(provento, snapshot.data_snapshot, fx_snapshot)
            if amount is None:
                receivables_complete = False
            else:
                selected_receivables += amount

        is_whole_portfolio = asset_filter == "Todas" and asset_code is None
        cash_value = _d(snapshot.saldo_caixa_brl) + _d(snapshot.saldo_caixa_usd) * _d(snapshot.usd_brl)
        wealth = (
            _d(snapshot.patrimonio_brl)
            if is_whole_portfolio
            else position_market + selected_receivables
        )
        purchases_to_date = ZERO
        sales_to_date = ZERO
        realized_to_date = ZERO
        for op in selected_operations_all:
            if op.data_operacao > snapshot.data_snapshot:
                continue
            amount = _d(op.valor_total) * (_d(op.cambio_brl) or Decimal("1"))
            if op.tipo == "COMPRA":
                purchases_to_date += amount
            else:
                sales_to_date += amount
                realized_value = operations_result.get(int(op.id))
                if realized_value is not None:
                    realized_to_date += realized_value
        for movement in selected_fixed_movements:
            if movement.data_movimentacao > snapshot.data_snapshot:
                continue
            amount = _d(movement.valor)
            result_value = rf_result.get(int(movement.id), ZERO)
            if movement.tipo == "APLICACAO":
                purchases_to_date += amount
            elif movement.tipo in {"RESGATE", "JUROS", "AMORTIZACAO"}:
                sales_to_date += amount
                realized_to_date += result_value
            elif movement.tipo == "IMPOSTO":
                sales_to_date -= amount
                realized_to_date += result_value

        dividends_to_date = sum((
            _d(item.valor_liquido_brl) for item in received_proventos
            if item.data_pagamento <= snapshot.data_snapshot
        ), ZERO)
        realized_to_date += dividends_to_date
        receivable_result = selected_receivables if not is_whole_portfolio else _d(snapshot.patrimonio_brl) - position_market - cash_value
        result_total = position_market + receivable_result + sales_to_date + dividends_to_date - purchases_to_date
        unrealized = position_market - cost
        total_return = result_total / purchases_to_date * Decimal("100") if purchases_to_date > ZERO else ZERO

        received_interval = ZERO
        flow_events = []
        interval_start = previous_snapshot.data_snapshot if previous_snapshot is not None else snapshot.data_snapshot
        for op in selected_operations_all:
            if interval_start < op.data_operacao <= snapshot.data_snapshot:
                amount = _d(op.valor_total) * (_d(op.cambio_brl) or Decimal("1"))
                flow_events.append((op.data_operacao, amount if op.tipo == "COMPRA" else -amount))
        for movement in selected_fixed_movements:
            if interval_start < movement.data_movimentacao <= snapshot.data_snapshot:
                amount = _d(movement.valor)
                flow_events.append((movement.data_movimentacao, amount if movement.tipo in {"APLICACAO", "IMPOSTO"} else -amount))
        for provento in received_proventos:
            if interval_start < provento.data_pagamento <= snapshot.data_snapshot:
                amount = _d(provento.valor_liquido_brl)
                received_interval += amount
                flow_events.append((provento.data_pagamento, -amount))

        interval_return = None
        annualized = None
        if previous_snapshot is not None and previous_value is not None:
            interval_return = _dietz_interval(
                previous_value, wealth, flow_events,
                previous_snapshot.data_snapshot, snapshot.data_snapshot,
            )

        row = {
            "Data": snapshot.data_snapshot,
            "Patrimônio (R$)": float(wealth),
            "Proventos recebidos (líquido) (R$)": float(received_interval),
            "Proventos líquidos acumulados (R$)": float(dividends_to_date),
            "Proventos a receber (R$)": float(selected_receivables),
            "Recebíveis completos": bool(receivables_complete),
            "Custo das posições (R$)": float(cost),
            "Custo das posições - proventos (R$)": float(cost - dividends_to_date),
            "Resultado realizado (R$)": float(realized_to_date),
            "Resultado não realizado (R$)": float(unrealized),
            "Resultado total (R$)": float(result_total),
            "Rentabilidade (%)": float(interval_return * Decimal("100")) if interval_return is not None else None,
            "Rentabilidade Total (%)": None,
            "Rentabilidade anualizada (%)": None,
            "_interval_return": interval_return,
            "Compras acumuladas (R$)": float(purchases_to_date),
            "Vendas acumuladas (R$)": float(sales_to_date),
            "_value": wealth,
        }
        all_snapshot_rows.append(row)
        previous_snapshot, previous_value = snapshot, wealth
    baseline = next((row for row in reversed(all_snapshot_rows) if row["Data"] < start), None)
    period_rows = [row for row in all_snapshot_rows if start <= row["Data"] <= end]
    if baseline is not None:
        growth_start = baseline["Data"]
        period_growth = Decimal("1")
        for row in period_rows:
            rate = row.get("_interval_return")
            if rate is not None:
                period_growth *= Decimal("1") + rate
            elapsed = (row["Data"] - growth_start).days
            row["Rentabilidade Total (%)"] = float(period_growth - Decimal("1")) * 100
            if elapsed > 0 and period_growth > ZERO:
                row["Rentabilidade anualizada (%)"] = float(
                    (period_growth ** (Decimal("365") / Decimal(elapsed)) - Decimal("1")) * Decimal("100")
                )
    elif period_rows:
        period_growth = Decimal("1")
        growth_start = period_rows[0]["Data"]
        for row in period_rows:
            rate = row.get("_interval_return")
            if rate is not None:
                period_growth *= Decimal("1") + rate
            row["Rentabilidade Total (%)"] = float(period_growth - Decimal("1")) * 100
            elapsed = (row["Data"] - growth_start).days
            if elapsed > 0 and period_growth > ZERO:
                row["Rentabilidade anualizada (%)"] = float(
                    (period_growth ** (Decimal("365") / Decimal(elapsed)) - Decimal("1")) * Decimal("100")
                )
    snapshot_rows = [row for row in all_snapshot_rows if start <= row["Data"] <= end]

    real_snapshot_rows, real_position_rows, ipca_status, ipca_competence = _real_valuation_rows(
        operations, actions, rf_movements, snapshots,
        snapshot_equity_items, snapshot_fixed_items, rf_records, proventos, start, end,
        asset_filter, asset_code,
    )

    for item in proventos:
        asset_class = _asset_label(item.ativo)
        if (asset_filter != "Todas" and asset_class != asset_filter) or (
            asset_code is not None and item.ativo.codigo != asset_code
        ):
            continue
        relevant_dates = (item.data_pagamento, item.data_com, item.data_ex)
        in_period = any(_in_period(day, start, end) for day in relevant_dates)
        if not in_period and any(relevant_dates):
            continue
        issues = []
        if item.status == "PENDENTE":
            issues.append("Pagamento ainda pendente")
        if item.data_pagamento is None:
            issues.append("Sem data de pagamento")
        if not item.imposto_confirmado:
            issues.append("Imposto não confirmado")
        if item.valor_liquido_brl is None:
            issues.append("Líquido em BRL indisponível")
        if item.moeda == "USD" and item.cambio_brl is None:
            issues.append("Câmbio histórico ausente")
        if issues:
            pending_rows.append({
                "Data": item.data_pagamento or item.data_com or item.data_ex,
                "Classe": asset_class,
                "Ativo": item.ativo.codigo,
                "Pendência": "; ".join(issues),
                "Origem": "Provento",
            })

    for action in actions:
        if action.tipo != "BONIFICACAO" or action.valor_custo_unitario is not None:
            continue
        if not _in_period(action.data_evento, start, end):
            continue
        # Corporate actions are global; include one only if the user held the asset around the event.
        eligibility_day = action.data_com or (action.data_evento - timedelta(days=1))
        owned_quantity = quantity_after_history(
            operations_by_asset.get(int(action.ativo_id), []),
            actions_by_asset.get(int(action.ativo_id), []),
            eligibility_day,
        )
        if owned_quantity <= ZERO:
            continue
        asset = next((op.ativo for op in operations if int(op.ativo_id) == int(action.ativo_id)), None)
        if asset is None or (asset_filter != "Todas" and _asset_label(asset) != asset_filter):
            continue
        pending_rows.append({
            "Data": action.data_evento, "Classe": _asset_label(asset), "Ativo": asset.codigo,
            "Pendência": "Valor fiscal da bonificação não informado", "Origem": "Evento corporativo",
        })

    annual = defaultdict(lambda: {
        "Ano": 0, "Classe": "", "Compras/aplicações (BRL)": 0.0,
        "Vendas/resgates (BRL)": 0.0, "Resultado realizado (BRL)": 0.0,
        "Proventos brutos conhecidos (BRL)": 0.0,
        "Imposto de proventos conhecido (BRL)": 0.0,
        "Proventos líquidos confirmados (BRL)": 0.0,
        "Juros recebidos (BRL)": 0.0, "Amortizações (BRL)": 0.0,
        "Imposto de renda fixa pago (BRL)": 0.0, "Itens sem base ou BRL confirmado": 0,
    })

    def annual_row(year: int, category: str):
        row = annual[(year, category)]
        row["Ano"] = year
        row["Classe"] = category
        return row

    for row in operation_rows:
        year = row["Data"].year
        bucket = annual_row(year, row["Classe"])
        if row["Operação"] == "COMPRA":
            bucket["Compras/aplicações (BRL)"] += row["Total (BRL)"]
        else:
            bucket["Vendas/resgates (BRL)"] += row["Total (BRL)"]
            if row["Resultado realizado estimado (BRL)"] is not None:
                bucket["Resultado realizado (BRL)"] += row["Resultado realizado estimado (BRL)"]
            else:
                bucket["Itens sem base ou BRL confirmado"] += 1

    for row in provento_rows:
        if row["Pagamento"] is None:
            continue
        bucket = annual_row(row["Pagamento"].year, row["Classe"])
        if row["Bruto (BRL)"] is None:
            bucket["Itens sem base ou BRL confirmado"] += 1
        else:
            bucket["Proventos brutos conhecidos (BRL)"] += row["Bruto (BRL)"]
        if row["Imposto (BRL)"] is not None and row["Imposto confirmado"] == "Sim":
            bucket["Imposto de proventos conhecido (BRL)"] += row["Imposto (BRL)"]
        if row["Líquido (BRL)"] is not None and row["Imposto confirmado"] == "Sim":
            bucket["Proventos líquidos confirmados (BRL)"] += row["Líquido (BRL)"]
            if row["Status"] == "PAGO":
                bucket["Resultado realizado (BRL)"] += row["Líquido (BRL)"]

    for row in fixed_rows:
        year = row["Data"].year
        bucket = annual_row(year, f"Renda fixa — {row['Produto']}")
        if row["Movimentação"] == "APLICACAO":
            bucket["Compras/aplicações (BRL)"] += row["Valor (R$)"]
        elif row["Movimentação"] in {"RESGATE", "AMORTIZACAO"}:
            bucket["Vendas/resgates (BRL)"] += row["Valor (R$)"]
            bucket["Resultado realizado (BRL)"] += row["Resultado realizado registrado (R$)"]
            if row["Movimentação"] == "AMORTIZACAO":
                bucket["Amortizações (BRL)"] += row["Valor (R$)"]
        elif row["Movimentação"] == "JUROS":
            bucket["Juros recebidos (BRL)"] += row["Valor (R$)"]
            bucket["Resultado realizado (BRL)"] += row["Resultado realizado registrado (R$)"]
        elif row["Movimentação"] == "IMPOSTO":
            bucket["Imposto de renda fixa pago (BRL)"] += row["Valor (R$)"]
            bucket["Resultado realizado (BRL)"] += row["Resultado realizado registrado (R$)"]

    paid_net_period = sum((
        _d(item.valor_liquido_brl) for item in proventos
        if item.status == "PAGO" and item.imposto_confirmado and item.data_pagamento is not None
        and start <= item.data_pagamento <= end and item.valor_liquido_brl is not None
        and _matches_report_filter(_asset_label(item.ativo), item.ativo.codigo, asset_filter, asset_code)
    ), ZERO)
    return {
        "snapshots": [{key: value for key, value in row.items() if not key.startswith("_")} for row in snapshot_rows],
        "proventos_liquidos_periodo": float(paid_net_period),
        "rentabilidade_real_mensal": real_snapshot_rows,
        "posicoes_corrigidas": real_position_rows,
        "ipca_status": ipca_status,
        "ipca_competencia": ipca_competence,
        "operacoes": operation_rows,
        "proventos": provento_rows,
        "renda_fixa": fixed_rows,
        "resumo_anual": sorted(annual.values(), key=lambda row: (row["Ano"], row["Classe"])),
        "pendencias": sorted(pending_rows, key=lambda row: (row["Data"] or date.min, row["Classe"], row["Ativo"])),
    }


def _real_valuation_rows(
    operations, actions, rf_movements, snapshots, equity_items, fixed_items, rf_records,
    proventos, start, end, asset_filter, asset_code,
):
    if not snapshots:
        return [], [], "Não há snapshots no período para calcular a rentabilidade real.", None

    record_by_id = {int(record.id): record for record in rf_records}

    earliest_dates = [
        operation.data_operacao for operation in operations
        if _matches_report_filter(_asset_label(operation.ativo), operation.ativo.codigo, asset_filter, asset_code)
    ]
    earliest_dates.extend(
        movement.data_movimentacao for movement in rf_movements
        if movement.tipo == "APLICACAO"
        and (record := record_by_id.get(int(movement.renda_fixa_id))) is not None
        and _matches_report_filter("Renda fixa", record.tesouro_titulo or record.descricao, asset_filter, asset_code)
    )
    earliest = min(earliest_dates, default=start)
    observation_end = min(end, max(snapshot.data_snapshot for snapshot in snapshots))
    observations, error = fetch_ipca(earliest, observation_end)
    if error:
        return [], [], error, None
    rates = rate_map(observations)
    projected_competences = {
        (point.date.year, point.date.month) for point in observations if point.estimated
    }
    last_competence = latest_ipca_competence(observations, observation_end)
    if last_competence is None:
        return [], [], "Não há IPCA publicado nem projeção manual no período.", None

    equity_by_snapshot = defaultdict(list)
    fixed_by_snapshot = defaultdict(list)
    for item in equity_items:
        equity_by_snapshot[int(item.snapshot_id)].append(item)
    for item in fixed_items:
        fixed_by_snapshot[int(item.snapshot_id)].append(item)
    movements_by_record = defaultdict(list)
    for movement in rf_movements:
        movements_by_record[int(movement.renda_fixa_id)].append(movement)

    rows = []
    details_by_snapshot = {}
    for snapshot in snapshots:
        snapshot_id = int(snapshot.id)
        positions = [
            item for item in equity_by_snapshot.get(snapshot_id, [])
            if _matches_report_filter(_snapshot_asset_class(item.tipo), item.codigo, asset_filter, asset_code)
        ]
        fixed_positions = [
            item for item in fixed_by_snapshot.get(snapshot_id, [])
            if _matches_report_filter("Renda fixa", item.descricao, asset_filter, asset_code)
        ]
        corrected_equity = equity_costs_corrected_by_ipca(
            operations, actions, snapshot.data_snapshot, rates
        )
        corrected_fixed = {}
        if month_end((snapshot.data_snapshot.year, snapshot.data_snapshot.month)) <= month_end(last_competence):
            for item in fixed_positions:
                corrected_fixed[int(item.renda_fixa_id)] = fixed_income_cost_corrected_by_ipca(
                    movements_by_record.get(int(item.renda_fixa_id), []), snapshot.data_snapshot, rates
                )

        issues = []
        if (snapshot.data_snapshot.year, snapshot.data_snapshot.month) > last_competence:
            issues.append(f"IPCA da competência {snapshot.data_snapshot:%m/%Y} ainda não publicado")
        corrected_rows = []
        corrected_total = ZERO
        market_total = ZERO
        nominal_cost = ZERO
        dividends_received = ZERO
        dividends_real_corrected = ZERO
        for item in positions:
            market = _d(item.valor_mercado_brl)
            nominal_cost += _d(item.custo_posicao_brl)
            market_total += market
            cost_entry = corrected_equity.get(int(item.ativo_id))
            adjusted_cost = cost_entry.get("custo_economico_corrigido_brl") if cost_entry else None
            reason = cost_entry.get("motivo") if cost_entry else "Não foi possível reconstruir o custo da posição."
            if adjusted_cost is None:
                issues.append(f"{item.codigo}: {reason or 'custo corrigido indisponível'}")
            else:
                corrected_total += adjusted_cost
            corrected_rows.append({
                "Data do snapshot": snapshot.data_snapshot,
                "Classe": item.tipo,
                "Ativo": item.codigo,
                "Quantidade": float(_d(item.quantidade)),
                "Valor de mercado (R$)": float(market),
                "Custo nominal (R$)": float(_d(item.custo_posicao_brl)),
                "Custo econômico corrigido (R$)": float(adjusted_cost) if adjusted_cost is not None else None,
                "Resultado real da posição (R$)": float(market - adjusted_cost) if adjusted_cost is not None else None,
                "Rentabilidade real da posição (%)": float((market / adjusted_cost - Decimal("1")) * Decimal("100")) if adjusted_cost and adjusted_cost > ZERO else None,
                "Pendência": reason if adjusted_cost is None else "",
            })
        for item in fixed_positions:
            market = _d(item.valor_mercado_brl)
            nominal_cost += _d(item.custo_posicao_brl)
            market_total += market
            adjusted_cost, reason = corrected_fixed.get(int(item.renda_fixa_id), (None, "IPCA não disponível"))
            if adjusted_cost is None:
                issues.append(f"{item.descricao}: {reason or 'custo corrigido indisponível'}")
            else:
                corrected_total += adjusted_cost
            corrected_rows.append({
                "Data do snapshot": snapshot.data_snapshot,
                "Classe": "Renda fixa",
                "Ativo": item.descricao,
                "Quantidade": float(_d(item.quantidade)),
                "Valor de mercado (R$)": float(market),
                "Custo nominal (R$)": float(_d(item.custo_posicao_brl)),
                "Custo econômico corrigido (R$)": float(adjusted_cost) if adjusted_cost is not None else None,
                "Resultado real da posição (R$)": float(market - adjusted_cost) if adjusted_cost is not None else None,
                "Rentabilidade real da posição (%)": float((market / adjusted_cost - Decimal("1")) * Decimal("100")) if adjusted_cost and adjusted_cost > ZERO else None,
                "Pendência": reason or "",
            })

        for provento in proventos:
            if not _matches_report_filter(_asset_label(provento.ativo), provento.ativo.codigo, asset_filter, asset_code):
                continue
            if not (
                provento.status == "PAGO" and provento.imposto_confirmado
                and provento.data_pagamento is not None and provento.data_pagamento <= snapshot.data_snapshot
                and provento.valor_liquido_brl is not None
            ):
                continue
            net_value = _d(provento.valor_liquido_brl)
            dividends_received += net_value
            factor, missing = ipca_factor_between_months(
                provento.data_pagamento, snapshot.data_snapshot, rates,
            )
            if factor is None:
                issues.append(
                    f"IPCA não disponível para corrigir provento de {provento.ativo.codigo}: "
                    + ", ".join(f"{month[1]:02d}/{month[0]}" for month in missing)
                )
            else:
                dividends_real_corrected += net_value * factor

        status = "Disponível" if not issues else "IPCA/custo incompleto"
        real_gain = market_total + dividends_real_corrected - corrected_total if not issues else None
        real_return = (real_gain / corrected_total * Decimal("100")) if real_gain is not None and corrected_total > ZERO else None
        earliest_dates = [
            op.data_operacao for op in operations
            if _matches_report_filter(_asset_label(op.ativo), op.ativo.codigo, asset_filter, asset_code)
            and op.tipo == "COMPRA" and op.data_operacao <= snapshot.data_snapshot
        ]
        earliest_dates.extend(
            movement.data_movimentacao for movement in rf_movements
            if movement.tipo == "APLICACAO" and movement.data_movimentacao <= snapshot.data_snapshot
            and (record := record_by_id.get(int(movement.renda_fixa_id))) is not None
            and _matches_report_filter("Renda fixa", record.tesouro_titulo or record.descricao, asset_filter, asset_code)
        )
        elapsed = (snapshot.data_snapshot - min(earliest_dates)).days if earliest_dates else 0
        real_annualized = None
        if real_return is not None and elapsed > 0 and Decimal("1") + real_return / Decimal("100") > ZERO:
            real_annualized = (
                (Decimal("1") + real_return / Decimal("100")) ** (Decimal("365") / Decimal(elapsed))
                - Decimal("1")
            ) * Decimal("100")
        rows.append({
            "Data": snapshot.data_snapshot,
            "IPCA corrigido até": (
                f"{snapshot.data_snapshot.month:02d}/{snapshot.data_snapshot.year}"
                if (snapshot.data_snapshot.year, snapshot.data_snapshot.month) <= last_competence
                else f"{last_competence[1]:02d}/{last_competence[0]}"
            ),
            "Fonte do IPCA": (
                "Projeção manual"
                if (snapshot.data_snapshot.year, snapshot.data_snapshot.month) in projected_competences
                else "BRAPI"
            ),
            "Status": status,
            "Patrimônio em posições (R$)": float(market_total),
            "Custo nominal (R$)": float(nominal_cost),
            "Proventos recebidos (líquido) (R$)": float(dividends_received),
            "Proventos recebidos corrigidos (R$)": float(dividends_real_corrected),
            "Custo nominal menos proventos (R$)": float(nominal_cost - dividends_received),
            "Custo econômico corrigido menos proventos corrigidos (R$)": float(corrected_total - dividends_real_corrected) if not issues else None,
            "Custo econômico corrigido (R$)": float(corrected_total) if not issues else None,
            "Resultado real das posições (R$)": float(real_gain) if real_gain is not None else None,
            "Rentabilidade real das posições (%)": float(real_return) if real_return is not None else None,
            "Rentabilidade real (%)": float(real_return) if real_return is not None else None,
            "Rentabilidade real anualizada (%)": float(real_annualized) if real_annualized is not None else None,
            "Pendências": "; ".join(dict.fromkeys(issues)),
        })
        details_by_snapshot[snapshot_id] = corrected_rows

    latest_valid = next((snap for snap in reversed(snapshots) if start <= snap.data_snapshot <= end and next(
        (row for row in rows if row["Data"] == snap.data_snapshot and row["Status"] == "Disponível"), None
    )), None)
    details = details_by_snapshot.get(int(latest_valid.id), []) if latest_valid else []
    latest_is_projected = last_competence in projected_competences
    status_text = (
        f"IPCA com projeção manual para {last_competence[1]:02d}/{last_competence[0]}"
        if latest_is_projected
        else f"IPCA realizado da BRAPI disponível até {last_competence[1]:02d}/{last_competence[0]}"
    )
    if latest_is_projected:
        status_text += "; o valor será substituído quando a BRAPI publicar o realizado"
    if not latest_valid:
        status_text += "; não foi possível corrigir todas as posições de um fechamento no período"
    return [row for row in rows if start <= row["Data"] <= end], details, status_text, last_competence
