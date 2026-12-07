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


def build_investment_report(usuario_id: int, start: date, end: date, asset_filter: str = "Todas") -> dict[str, list[dict]]:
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
            PortfolioSnapshot.data_snapshot >= start,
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

    provento_rows = []
    for item in proventos:
        asset_class = _asset_label(item.ativo)
        if asset_filter != "Todas" and asset_class != asset_filter:
            continue
        if not (
            _in_period(item.data_pagamento, start, end)
            or (item.data_pagamento is None and (_in_period(item.data_com, start, end) or _in_period(item.data_ex, start, end)))
        ):
            continue
        provento_rows.append({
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
            "Câmbio BRL": float(item.cambio_brl) if item.cambio_brl is not None else None,
            "Bruto (BRL)": float(item.valor_bruto_brl) if item.valor_bruto_brl is not None else None,
            "Imposto (BRL)": float(item.imposto_brl) if item.imposto_brl is not None else None,
            "Líquido (BRL)": float(item.valor_liquido_brl) if item.valor_liquido_brl is not None else None,
            "Reinvestido registrado (BRL)": float(reinvested_by_provento[int(item.id)]),
            "Imposto confirmado": "Sim" if item.imposto_confirmado else "Não",
            "Origem": item.origem,
        })

    fixed_rows = []
    for movement in rf_movements:
        if not _in_period(movement.data_movimentacao, start, end):
            continue
        record = record_by_id.get(int(movement.renda_fixa_id))
        if record is None or (asset_filter not in {"Todas", "Renda fixa"}):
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

    snapshot_rows = []
    for item in snapshots:
        receivables = proventos_receivable_value(
            proventos, item.data_snapshot,
            _d(item.usd_brl) if item.usd_brl is not None else None,
        )
        snapshot_rows.append({
            "Data": item.data_snapshot,
            "Patrimônio (R$)": float(_d(item.patrimonio_brl)),
            "Proventos a receber (R$)": float(_d(receivables["valor_brl"])),
            "Recebíveis completos": bool(receivables["completo"]),
            "Custo das posições (R$)": float(_d(item.custo_posicoes_brl)),
            "Resultado realizado (R$)": float(_d(item.resultado_realizado_brl)),
            "Resultado não realizado (R$)": float(_d(item.resultado_nao_realizado_brl)),
            "Resultado total (R$)": float(_d(item.resultado_total_brl)),
            "Rentabilidade (%)": float(_d(item.rentabilidade_pct)),
            "Compras acumuladas (R$)": float(_d(item.total_compras_brl)),
            "Vendas acumuladas (R$)": float(_d(item.total_vendas_brl)),
        })

    real_snapshot_rows, real_position_rows, ipca_status, ipca_competence = _real_valuation_rows(
        operations, actions, rf_movements, snapshots,
        snapshot_equity_items, snapshot_fixed_items, start, end,
    )

    for item in proventos:
        asset_class = _asset_label(item.ativo)
        if asset_filter != "Todas" and asset_class != asset_filter:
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

    return {
        "snapshots": snapshot_rows,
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
    operations, actions, rf_movements, snapshots, equity_items, fixed_items, start, end,
):
    if not snapshots:
        return [], [], "Não há snapshots no período para calcular a rentabilidade real.", None

    earliest_dates = [operation.data_operacao for operation in operations]
    earliest_dates.extend(movement.data_movimentacao for movement in rf_movements if movement.tipo == "APLICACAO")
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
        positions = equity_by_snapshot.get(snapshot_id, [])
        fixed_positions = fixed_by_snapshot.get(snapshot_id, [])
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

        status = "Disponível" if not issues else "IPCA/custo incompleto"
        real_gain = market_total - corrected_total if not issues else None
        real_return = (real_gain / corrected_total * Decimal("100")) if real_gain is not None and corrected_total > ZERO else None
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
            "Custo econômico corrigido (R$)": float(corrected_total) if not issues else None,
            "Resultado real das posições (R$)": float(real_gain) if real_gain is not None else None,
            "Rentabilidade real das posições (%)": float(real_return) if real_return is not None else None,
            "Pendências": "; ".join(dict.fromkeys(issues)),
        })
        details_by_snapshot[snapshot_id] = corrected_rows

    valid = [snapshot for snapshot in reversed(snapshots) if next(
        (row for row in rows if row["Data"] == snapshot.data_snapshot and row["Status"] == "Disponível"), None
    )]
    latest_valid = valid[0] if valid else None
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
    return rows, details, status_text, last_competence
