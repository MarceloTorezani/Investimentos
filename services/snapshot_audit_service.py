from calendar import monthrange
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import select

from config.database import get_session
from database.fixed_income_models import PortfolioSnapshotRendaFixaItem, RendaFixa, RendaFixaMovimentacao
from database.investment_models import Operacao
from database.proventos_models import Provento
from database.snapshot_models import PortfolioSnapshot, PortfolioSnapshotItem
from services.monthly_snapshot_rebuild_service import list_snapshot_rebuild_audits, latest_snapshot_rebuild_audit
from services.snapshot_service import _d, _now_sp

ZERO = Decimal("0")
TOLERANCE = Decimal("0.01")


def _last_complete_month_end(today: date) -> date:
    return date(today.year, today.month, 1) - timedelta(days=1)


def _month_ends(start: date, end: date) -> list[date]:
    current = date(start.year, start.month, 1)
    dates = []
    while current <= end:
        last_day = date(current.year, current.month, monthrange(current.year, current.month)[1])
        if last_day <= end:
            dates.append(last_day)
        current = date(current.year + (current.month == 12), 1 if current.month == 12 else current.month + 1, 1)
    return dates


def _reason_for_day(day: date, audit: dict | None) -> str | None:
    if not audit:
        return None
    prefixes = (day.strftime("%d/%m/%Y"), day.isoformat())
    for item in audit.get("ignorados", []):
        if isinstance(item, str) and item.startswith(prefixes):
            return item.split(": ", 1)[1] if ": " in item else item
    for item in audit.get("erros", []):
        if isinstance(item, str) and item.startswith(prefixes):
            return item.split(": ", 1)[1] if ": " in item else item
    return None


def get_snapshot_audit_report(usuario_id: int, *, today: date | None = None) -> dict[str, object]:
    today = today or _now_sp().date()
    end_date = today if today.day == monthrange(today.year, today.month)[1] else _last_complete_month_end(today)

    with get_session() as db:
        operations = db.scalars(select(Operacao).where(
            Operacao.usuario_id == usuario_id,
            Operacao.tipo == "COMPRA",
        ).order_by(Operacao.data_operacao, Operacao.id)).all()
        rf_movements = db.scalars(select(RendaFixaMovimentacao).where(
            RendaFixaMovimentacao.usuario_id == usuario_id,
            RendaFixaMovimentacao.tipo == "APLICACAO",
        ).order_by(RendaFixaMovimentacao.data_movimentacao, RendaFixaMovimentacao.id)).all()
        records = db.scalars(select(RendaFixa).where(
            RendaFixa.usuario_id == usuario_id,
        )).all()
        snapshots = db.scalars(select(PortfolioSnapshot).where(
            PortfolioSnapshot.usuario_id == usuario_id,
        ).order_by(PortfolioSnapshot.data_snapshot, PortfolioSnapshot.id)).all()
        snapshot_ids = [int(snapshot.id) for snapshot in snapshots]
        equity_items = db.scalars(select(PortfolioSnapshotItem).where(
            PortfolioSnapshotItem.usuario_id == usuario_id,
            PortfolioSnapshotItem.snapshot_id.in_(snapshot_ids),
        )).all() if snapshot_ids else []
        fixed_items = db.scalars(select(PortfolioSnapshotRendaFixaItem).where(
            PortfolioSnapshotRendaFixaItem.usuario_id == usuario_id,
            PortfolioSnapshotRendaFixaItem.snapshot_id.in_(snapshot_ids),
        )).all() if snapshot_ids else []
        proventos = db.scalars(select(Provento).where(
            Provento.usuario_id == usuario_id,
        )).all()

    starts = [op.data_operacao for op in operations]
    starts.extend(m.data_movimentacao for m in rf_movements)
    starts.extend(record.data_aplicacao for record in records)
    if not starts:
        return {
            "sem_aplicacoes": True, "meses": [], "divergencias": [],
            "alocacao_ultimo_snapshot": [], "ultimo_snapshot": None,
            "auditoria_execucao": latest_snapshot_rebuild_audit(usuario_id),
            "historico_execucoes": list_snapshot_rebuild_audits(usuario_id),
            "meses_esperados": 0, "meses_com_snapshot": 0,
        }

    first_day = min(starts)
    expected_dates = _month_ends(first_day, end_date)
    snapshot_by_date = {snapshot.data_snapshot: snapshot for snapshot in snapshots}
    latest_audit = latest_snapshot_rebuild_audit(usuario_id)
    equity_by_snapshot: dict[int, list] = {}
    fixed_by_snapshot: dict[int, list] = {}
    for item in equity_items:
        equity_by_snapshot.setdefault(int(item.snapshot_id), []).append(item)
    for item in fixed_items:
        fixed_by_snapshot.setdefault(int(item.snapshot_id), []).append(item)

    monthly_rows = []
    anomalies = []
    previous_snapshot = None
    for day in expected_dates:
        snapshot = snapshot_by_date.get(day)
        if snapshot is None:
            reason = _reason_for_day(day, latest_audit)
            monthly_rows.append({
                "Data": day,
                "Status": "Ignorado" if reason else "Sem snapshot",
                "Motivo": reason or "Não há snapshot salvo para este fechamento.",
                "Patrimônio (R$)": None,
                "Custo (R$)": None,
                "Resultado (R$)": None,
                "Realizado (R$)": None,
                "Não realizado (R$)": None,
                "Rentabilidade (%)": None,
                "Compras desde fechamento anterior (R$)": None,
                "Vendas desde fechamento anterior (R$)": None,
                "Proventos a receber (R$)": None,
                "Diferença patrimônio vs itens (R$)": None,
                "Diferença custo vs itens (R$)": None,
            })
            continue

        equity = equity_by_snapshot.get(int(snapshot.id), [])
        fixed = fixed_by_snapshot.get(int(snapshot.id), [])
        item_market = sum((_d(item.valor_mercado_brl) for item in equity), ZERO)
        item_market += sum((_d(item.valor_mercado_brl) for item in fixed), ZERO)
        item_cost = sum((_d(item.custo_posicao_brl) for item in equity), ZERO)
        item_cost += sum((_d(item.custo_posicao_brl) for item in fixed), ZERO)
        cash_brl = _d(snapshot.saldo_caixa_brl)
        cash_usd = _d(snapshot.saldo_caixa_usd)
        fx = _d(snapshot.usd_brl) if snapshot.usd_brl is not None else None
        cash_value = cash_brl + (cash_usd * fx if fx is not None else ZERO)
        from services.provento_service import proventos_receivable_value
        receivables = proventos_receivable_value(proventos, day, fx)
        receivable_value = _d(receivables["valor_brl"])
        wealth_difference = _d(snapshot.patrimonio_brl) - (item_market + cash_value + receivable_value)
        cost_difference = _d(snapshot.custo_posicoes_brl) - item_cost
        notes = []
        if _d(snapshot.patrimonio_brl) <= ZERO:
            notes.append("Patrimônio nulo ou zero")
        if abs(cash_brl) > TOLERANCE or abs(cash_usd) > TOLERANCE:
            notes.append("Saldo de caixa diferente de zero")
        if abs(wealth_difference) > TOLERANCE:
            notes.append("Patrimônio diverge da soma dos itens")
        if abs(cost_difference) > TOLERANCE:
            notes.append("Custo diverge da soma dos itens")
        if not receivables["completo"]:
            notes.append("Há provento elegível sem imposto confirmado ou câmbio histórico")
        status = "Divergência" if notes else "Conciliado"
        reason = "; ".join(notes)
        if notes:
            anomalies.append({"Data": day, "Tipo": status, "Detalhe": reason})

        previous_buys = _d(previous_snapshot.total_compras_brl) if previous_snapshot else ZERO
        previous_sales = _d(previous_snapshot.total_vendas_brl) if previous_snapshot else ZERO
        monthly_rows.append({
            "Data": day,
            "Status": status,
            "Motivo": reason,
            "Patrimônio (R$)": float(_d(snapshot.patrimonio_brl)),
            "Custo (R$)": float(_d(snapshot.custo_posicoes_brl)),
            "Resultado (R$)": float(_d(snapshot.resultado_total_brl)),
            "Realizado (R$)": float(_d(snapshot.resultado_realizado_brl)),
            "Não realizado (R$)": float(_d(snapshot.resultado_nao_realizado_brl)),
            "Rentabilidade (%)": float(_d(snapshot.rentabilidade_pct)),
            "Compras desde fechamento anterior (R$)": float(_d(snapshot.total_compras_brl) - previous_buys),
            "Vendas desde fechamento anterior (R$)": float(_d(snapshot.total_vendas_brl) - previous_sales),
            "Proventos a receber (R$)": float(receivable_value),
            "Diferença patrimônio vs itens (R$)": float(wealth_difference),
            "Diferença custo vs itens (R$)": float(cost_difference),
        })
        previous_snapshot = snapshot

    latest_month_end = next((day for day in reversed(expected_dates) if day in snapshot_by_date), None)
    latest_snapshot = snapshot_by_date.get(latest_month_end) if latest_month_end else None
    allocation = []
    if latest_snapshot:
        grouped = {}
        for item in equity_by_snapshot.get(int(latest_snapshot.id), []):
            label = item.tipo or "Renda variável"
            entry = grouped.setdefault(label, {"Tipo": label, "Patrimônio (R$)": ZERO, "Custo (R$)": ZERO})
            entry["Patrimônio (R$)"] += _d(item.valor_mercado_brl)
            entry["Custo (R$)"] += _d(item.custo_posicao_brl)
        fixed = fixed_by_snapshot.get(int(latest_snapshot.id), [])
        if fixed:
            entry = grouped.setdefault("Renda fixa", {"Tipo": "Renda fixa", "Patrimônio (R$)": ZERO, "Custo (R$)": ZERO})
            entry["Patrimônio (R$)"] += sum((_d(item.valor_mercado_brl) for item in fixed), ZERO)
            entry["Custo (R$)"] += sum((_d(item.custo_posicao_brl) for item in fixed), ZERO)
        allocation = [{key: float(value) if isinstance(value, Decimal) else value for key, value in row.items()} for row in grouped.values()]
        receivables = proventos_receivable_value(
            proventos, latest_snapshot.data_snapshot,
            _d(latest_snapshot.usd_brl) if latest_snapshot.usd_brl is not None else None,
        )
        if _d(receivables["valor_brl"]) > ZERO:
            grouped_receivable = {
                "Tipo": "Proventos a receber",
                "Patrimônio (R$)": _d(receivables["valor_brl"]),
                "Custo (R$)": ZERO,
            }
            allocation.append(grouped_receivable)

    missing = sum(1 for row in monthly_rows if row["Status"] in {"Sem snapshot", "Ignorado"})
    return {
        "sem_aplicacoes": False,
        "meses": monthly_rows,
        "divergencias": anomalies,
        "alocacao_ultimo_snapshot": allocation,
        "ultimo_snapshot": latest_snapshot,
        "auditoria_execucao": latest_audit,
        "historico_execucoes": list_snapshot_rebuild_audits(usuario_id),
        "meses_esperados": len(expected_dates),
        "meses_com_snapshot": len(expected_dates) - missing,
    }
