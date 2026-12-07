"""Return calculations treating purchases as contributions and sales/dividends as withdrawals.

TWR uses Modified Dietz between available portfolio snapshots because the
application does not yet store an end-of-day valuation for every trading day.
Idle cash is excluded from return valuation by design.
"""
from calendar import monthrange
from datetime import date, datetime
from decimal import Decimal
import math
from zoneinfo import ZoneInfo

from sqlalchemy import desc, func, or_, select

from config.database import get_session
from database.investment_models import Operacao
from database.proventos_models import Provento
from database.snapshot_models import PortfolioSnapshot
from database.fixed_income_models import RendaFixaMovimentacao
from services.inflation_service import (
    fetch_ipca,
    ipca_factor_between_months,
    latest_ipca_competence,
    month_end,
    rate_map,
)

ZERO = Decimal("0")


def _d(value) -> Decimal:
    return Decimal(str(value)) if value is not None else ZERO


def _xnpv(rate: float, flows: list[tuple[date, float]]) -> float:
    first_date = min(d for d, _ in flows)
    try:
        return sum(amount / (1 + rate) ** ((d - first_date).days / 365.0) for d, amount in flows)
    except (OverflowError, ZeroDivisionError):
        return math.copysign(float("inf"), flows[0][1])


def _xirr(flows: list[tuple[date, float]]) -> float | None:
    """Solve XIRR with Newton iteration and a bracketed bisection fallback."""
    if not flows or not any(amount < 0 for _, amount in flows) or not any(amount > 0 for _, amount in flows):
        return None
    flows = sorted(flows, key=lambda item: item[0])
    first_date = flows[0][0]
    if flows[-1][0] == first_date:
        return None

    rate = 0.1
    for _ in range(100):
        value = _xnpv(rate, flows)
        derivative = 0.0
        for flow_date, amount in flows:
            years = (flow_date - first_date).days / 365.0
            derivative -= years * amount / (1 + rate) ** (years + 1)
        if not math.isfinite(value) or not math.isfinite(derivative) or abs(derivative) < 1e-14:
            break
        next_rate = rate - value / derivative
        if next_rate <= -0.9999 or next_rate > 1e6 or not math.isfinite(next_rate):
            break
        if abs(next_rate - rate) < 1e-10:
            return next_rate if abs(_xnpv(next_rate, flows)) < 0.01 else None
        rate = next_rate

    rates = [-0.9999, -0.99, -0.9, -0.5, -0.2, 0.0, 0.1, 0.25, 0.5, 1.0, 2.0, 5.0, 10.0, 25.0, 100.0, 1000.0, 1e6]
    previous_rate = rates[0]
    previous_value = _xnpv(previous_rate, flows)
    for candidate in rates[1:]:
        candidate_value = _xnpv(candidate, flows)
        if previous_value == 0:
            return previous_rate
        if candidate_value == 0 or (previous_value < 0) != (candidate_value < 0):
            low, high = previous_rate, candidate
            low_value = previous_value
            for _ in range(160):
                middle = (low + high) / 2
                middle_value = _xnpv(middle, flows)
                if abs(middle_value) < 0.01 or high - low < 1e-10:
                    return middle
                if (low_value < 0) != (middle_value < 0):
                    high = middle
                else:
                    low, low_value = middle, middle_value
            return (low + high) / 2
        previous_rate, previous_value = candidate, candidate_value
    return None


def _dietz_return(begin_value: Decimal, end_value: Decimal, flows: list[tuple[date, Decimal]], start: date, end: date) -> Decimal | None:
    """Modified Dietz return for one snapshot interval; flows are contributions."""
    if begin_value <= ZERO or end <= start:
        return None
    days = Decimal((end - start).days)
    weighted_flows = ZERO
    total_flows = ZERO
    for flow_date, amount in flows:
        total_flows += amount
        weight = Decimal(max(0, min((end - flow_date).days, (end - start).days))) / days
        weighted_flows += amount * weight
    denominator = begin_value + weighted_flows
    if denominator <= ZERO:
        return None
    result = (end_value - begin_value - total_flows) / denominator
    return result if result > Decimal("-1") else None


def _snapshot_market_value(snapshot: PortfolioSnapshot) -> Decimal | None:
    """Remove idle BRL/USD cash from the saved total portfolio valuation."""
    cash_brl = _d(snapshot.saldo_caixa_brl)
    cash_usd = _d(snapshot.saldo_caixa_usd)
    if cash_usd != ZERO and snapshot.usd_brl is None:
        return None
    return _d(snapshot.patrimonio_brl) - cash_brl - cash_usd * _d(snapshot.usd_brl)


def calculate_performance(usuario_id: int, portfolio: dict) -> dict:
    """Treat purchases as contributions and sales/dividends as withdrawals."""
    valuation_date = datetime.now(ZoneInfo("America/Sao_Paulo")).date()
    with get_session() as db:
        proventos_sem_confirmacao = db.scalar(select(func.count(Provento.id)).where(
            Provento.usuario_id == usuario_id,
            Provento.status == "PAGO",
            Provento.data_pagamento.is_not(None),
            Provento.data_pagamento <= valuation_date,
            or_(
                Provento.imposto_confirmado.is_(False),
                Provento.valor_liquido_brl.is_(None),
                Provento.data_pagamento.is_(None),
            ),
        )) or 0
        operations = db.scalars(select(Operacao).where(
            Operacao.usuario_id == usuario_id,
        ).order_by(Operacao.data_operacao.asc(), Operacao.id.asc())).all()
        proventos = db.scalars(select(Provento).where(
            Provento.usuario_id == usuario_id,
            Provento.status == "PAGO",
            Provento.imposto_confirmado.is_(True),
            Provento.valor_liquido_brl.is_not(None),
            Provento.data_pagamento.is_not(None),
            Provento.data_pagamento <= valuation_date,
        ).order_by(Provento.data_pagamento.asc(), Provento.id.asc())).all()
        renda_fixa_movs = db.scalars(select(RendaFixaMovimentacao).where(
            RendaFixaMovimentacao.usuario_id == usuario_id,
        ).order_by(RendaFixaMovimentacao.data_movimentacao.asc(), RendaFixaMovimentacao.id.asc())).all()
        snapshots = db.scalars(
            select(PortfolioSnapshot)
            .where(
                PortfolioSnapshot.usuario_id == usuario_id,
                PortfolioSnapshot.saldo_caixa_brl.is_not(None),
                PortfolioSnapshot.saldo_caixa_usd.is_not(None),
            )
            .order_by(desc(PortfolioSnapshot.data_snapshot))
            .limit(365)
        ).all()
        snapshots = list(reversed(snapshots))

    xirr_flows: list[tuple[date, float]] = []
    dietz_flows: list[tuple[date, Decimal]] = []
    for operation in operations:
        amount_brl = _d(operation.valor_total) * (_d(operation.cambio_brl) or Decimal("1"))
        if operation.tipo == "COMPRA":
            xirr_flows.append((operation.data_operacao, -float(amount_brl)))
            dietz_flows.append((operation.data_operacao, amount_brl))
        else:
            xirr_flows.append((operation.data_operacao, float(amount_brl)))
            dietz_flows.append((operation.data_operacao, -amount_brl))
    for provento in proventos:
        amount_brl = _d(provento.valor_liquido_brl)
        xirr_flows.append((provento.data_pagamento, float(amount_brl)))
        dietz_flows.append((provento.data_pagamento, -amount_brl))
    for movement in renda_fixa_movs:
        amount = _d(movement.valor)
        if movement.tipo == "APLICACAO":
            xirr_flows.append((movement.data_movimentacao, -float(amount)))
            dietz_flows.append((movement.data_movimentacao, amount))
        elif movement.tipo == "IMPOSTO":
            xirr_flows.append((movement.data_movimentacao, -float(amount)))
            dietz_flows.append((movement.data_movimentacao, amount))
        else:
            xirr_flows.append((movement.data_movimentacao, float(amount)))
            dietz_flows.append((movement.data_movimentacao, -amount))

    positions = portfolio.get("posicoes", [])
    valuation_available = (
        all(position.get("valor_mercado_brl") is not None for position in positions)
        and not portfolio.get("renda_fixa_erros")
        and portfolio.get("proventos_recebiveis_completos", True)
    )
    valuation = portfolio.get("valor_mercado_brl") if valuation_available else None
    if valuation is not None:
        xirr_flows.append((valuation_date, float(_d(valuation))))
    xirr_pct = _xirr(xirr_flows) if valuation_available else None

    snapshot_values = [(_snapshot_market_value(snapshot), snapshot) for snapshot in snapshots]
    snapshot_values = [(value, snapshot) for value, snapshot in snapshot_values if value is not None]
    snapshots = [snapshot for _, snapshot in snapshot_values]
    market_values = [value for value, _ in snapshot_values]

    chained_growth = Decimal("1")
    intervals = []
    for index, (previous, current) in enumerate(zip(snapshots, snapshots[1:])):
        start = previous.data_snapshot
        end = current.data_snapshot
        interval_flows = [(d, amount) for d, amount in dietz_flows if start < d <= end]
        result = _dietz_return(market_values[index], market_values[index + 1], interval_flows, start, end)
        if result is None:
            continue
        chained_growth *= Decimal("1") + result
        intervals.append({
            "data_inicio": start,
            "data_fim": end,
            "rentabilidade_pct": result * Decimal("100"),
            "fluxos_brl": sum((amount for _, amount in interval_flows), ZERO),
        })

    twr_pct = (chained_growth - Decimal("1")) * Decimal("100") if intervals else None
    first_snapshot_date = snapshots[0].data_snapshot if snapshots else None
    twr_days = (snapshots[-1].data_snapshot - first_snapshot_date).days if len(snapshots) >= 2 else 0
    twr_annualized_pct = None
    if twr_pct is not None and twr_days > 0 and chained_growth > ZERO:
        twr_annualized_pct = (chained_growth ** (Decimal("365") / Decimal(twr_days)) - Decimal("1")) * Decimal("100")

    real_xirr_pct = None
    real_twr_pct = None
    real_twr_annualized_pct = None
    real_xirr_terminal_date = None
    real_twr_data_start = None
    real_twr_data_end = None
    real_twr_intervals = []
    ipca_competence = None
    real_status = "Não há snapshots mensais suficientes para calcular rentabilidade real."
    flow_dates = [day for day, _ in xirr_flows]
    flow_dates.extend(snapshot.data_snapshot for snapshot in snapshots)
    if flow_dates:
        ipca_points, ipca_error = fetch_ipca(min(flow_dates), valuation_date)
        if ipca_error:
            real_status = ipca_error
        else:
            rates = rate_map(ipca_points)
            ipca_competence = latest_ipca_competence(ipca_points, valuation_date)
            projected_ipca_months = {
                (point.date.year, point.date.month) for point in ipca_points if point.estimated
            }
            if ipca_competence is None:
                real_status = "Não há IPCA publicado ou projetado para o período da carteira."
            else:
                cutoff = month_end(ipca_competence)
                monthly_snapshots = [
                    (value, snapshot) for value, snapshot in snapshot_values
                    if snapshot.data_snapshot <= cutoff
                    and snapshot.data_snapshot.day == monthrange(snapshot.data_snapshot.year, snapshot.data_snapshot.month)[1]
                ]
                monthly_snapshots.sort(key=lambda pair: pair[1].data_snapshot)
                if ipca_competence in projected_ipca_months:
                    real_status = (
                        f"Rentabilidade real calculada com projeção manual de IPCA para "
                        f"{ipca_competence[1]:02d}/{ipca_competence[0]}; a BRAPI substituirá o valor "
                        "quando publicar o IPCA realizado."
                    )
                else:
                    real_status = (
                        f"Rentabilidade real calculada com IPCA realizado da BRAPI até "
                        f"{ipca_competence[1]:02d}/{ipca_competence[0]}."
                    )

                if monthly_snapshots:
                    terminal_value, terminal_snapshot = monthly_snapshots[-1]
                    real_xirr_terminal_date = terminal_snapshot.data_snapshot
                    flows_to_terminal = [(day, amount) for day, amount in xirr_flows if day <= real_xirr_terminal_date]
                    if flows_to_terminal:
                        base_date = min(day for day, _ in flows_to_terminal)
                        real_flows = []
                        complete = True
                        xirr_missing = set()
                        for flow_date, amount in flows_to_terminal:
                            factor, missing = ipca_factor_between_months(base_date, flow_date, rates)
                            if factor is None:
                                complete = False
                                xirr_missing.update(missing)
                                break
                            real_flows.append((flow_date, amount / float(factor)))
                        terminal_factor, terminal_missing = ipca_factor_between_months(
                            base_date, real_xirr_terminal_date, rates
                        )
                        if terminal_factor is None:
                            complete = False
                            xirr_missing.update(terminal_missing)
                        if complete:
                            real_flows.append((real_xirr_terminal_date, float(terminal_value / terminal_factor)))
                            real_rate = _xirr(real_flows)
                            real_xirr_pct = Decimal(str(real_rate * 100)) if real_rate is not None else None
                        elif xirr_missing:
                            real_status += " A XIRR real não foi calculada; faltam competências de IPCA: " + ", ".join(
                                f"{month[1]:02d}/{month[0]}" for month in sorted(xirr_missing)
                            ) + "."

                    real_growth = Decimal("1")
                    real_complete = True
                    real_intervals_count = 0
                    for (previous_value, previous), (current_value, current) in zip(monthly_snapshots, monthly_snapshots[1:]):
                        start = previous.data_snapshot
                        end = current.data_snapshot
                        interval_flows = [(day, amount) for day, amount in dietz_flows if start < day <= end]
                        nominal_period = _dietz_return(previous_value, current_value, interval_flows, start, end)
                        if nominal_period is None:
                            continue
                        inflation_factor, missing = ipca_factor_between_months(start, end, rates)
                        if inflation_factor is None:
                            real_complete = False
                            real_twr_intervals.append({
                                "data_inicio": start, "data_fim": end,
                                "rentabilidade_pct": None,
                                "fluxos_brl": sum((amount for _, amount in interval_flows), ZERO),
                                "status": "IPCA ausente: " + ", ".join(f"{month[1]:02d}/{month[0]}" for month in missing),
                            })
                            continue
                        # Calculate Modified Dietz in the start date's purchasing power.
                        # Deflating each cash flow individually avoids treating every
                        # contribution as if it occurred at the interval end.
                        real_end_value = current_value / inflation_factor
                        real_interval_flows = []
                        interval_complete = True
                        for flow_date, amount in interval_flows:
                            flow_factor, flow_missing = ipca_factor_between_months(start, flow_date, rates)
                            if flow_factor is None:
                                interval_complete = False
                                real_complete = False
                                missing = sorted(set(missing) | set(flow_missing))
                                break
                            real_interval_flows.append((flow_date, amount / flow_factor))
                        if not interval_complete:
                            real_twr_intervals.append({
                                "data_inicio": start, "data_fim": end,
                                "rentabilidade_pct": None,
                                "fluxos_brl": sum((amount for _, amount in interval_flows), ZERO),
                                "status": "IPCA ausente: " + ", ".join(f"{month[1]:02d}/{month[0]}" for month in missing),
                            })
                            continue
                        real_period = _dietz_return(previous_value, real_end_value, real_interval_flows, start, end)
                        if real_period is None:
                            continue
                        real_growth *= Decimal("1") + real_period
                        real_intervals_count += 1
                        real_twr_intervals.append({
                            "data_inicio": start, "data_fim": end,
                            "rentabilidade_pct": real_period * Decimal("100"),
                            "fluxos_brl": sum((amount for _, amount in interval_flows), ZERO),
                            "status": "Disponível",
                        })
                    if real_intervals_count and real_complete:
                        real_twr_pct = (real_growth - Decimal("1")) * Decimal("100")
                        real_twr_data_start = monthly_snapshots[0][1].data_snapshot
                        real_twr_data_end = monthly_snapshots[-1][1].data_snapshot
                        real_days = (real_twr_data_end - real_twr_data_start).days
                        if real_days > 0 and real_growth > ZERO:
                            real_twr_annualized_pct = (
                                real_growth ** (Decimal("365") / Decimal(real_days)) - Decimal("1")
                            ) * Decimal("100")
                    elif not real_complete:
                        real_status += " Há intervalos sem IPCA publicado/projetado; o TWR real acumulado não é exibido."
                else:
                    real_status += " Não há snapshot de fechamento compatível com a última competência publicada."

    return {
        "xirr_pct": Decimal(str(xirr_pct * 100)) if xirr_pct is not None else None,
        "twr_pct": twr_pct,
        "twr_anualizada_pct": twr_annualized_pct,
        "xirr_real_pct": real_xirr_pct,
        "twr_real_pct": real_twr_pct,
        "twr_real_anualizada_pct": real_twr_annualized_pct,
        "twr_real_intervalos": real_twr_intervals,
        "twr_real_data_inicio": real_twr_data_start,
        "twr_real_data_fim": real_twr_data_end,
        "xirr_real_data_fim": real_xirr_terminal_date,
        "ipca_competencia": ipca_competence,
        "rentabilidade_real_status": real_status,
        "twr_intervalos": intervals,
        "twr_data_inicio": first_snapshot_date,
        "twr_data_fim": snapshots[-1].data_snapshot if snapshots else None,
        "twr_snapshots": len(snapshots),
        "fluxos_xirr": len(xirr_flows),
        "proventos_sem_confirmacao": int(proventos_sem_confirmacao),
        "valuation_disponivel": valuation_available,
    }
