"""Monthly IPCA helpers for real portfolio analytics.

Only published BRAPI observations are used here. The 0.3% estimate remains
specific to fixed-income valuation and is deliberately not used for real returns.
"""

from __future__ import annotations

from calendar import monthrange
from datetime import date
from decimal import Decimal

from services.corporate_action_math import apply_corporate_action, ordered_history
from services.brapi_fixed_income import MacroObservation, fetch_macro_series

ZERO = Decimal("0")
ONE = Decimal("1")


def month_key(day: date) -> tuple[int, int]:
    return day.year, day.month


def next_month(key: tuple[int, int]) -> tuple[int, int]:
    year, month = key
    return (year + 1, 1) if month == 12 else (year, month + 1)


def month_end(key: tuple[int, int]) -> date:
    year, month = key
    return date(year, month, monthrange(year, month)[1])


def rate_map(observations: list[MacroObservation]) -> dict[tuple[int, int], Decimal]:
    return {month_key(point.date): Decimal(str(point.value)) for point in observations}


def fetch_ipca(start: date, end: date) -> tuple[list[MacroObservation], str | None]:
    try:
        series = fetch_macro_series({"ipca"}, start, end)
        points = series.get("ipca", [])
        if not points:
            return [], "A BRAPI não retornou observações de IPCA para o período."
        return points, None
    except Exception as exc:
        return [], f"Não foi possível consultar o IPCA histórico na BRAPI: {exc}"


def latest_ipca_competence(observations: list[MacroObservation], not_after: date) -> tuple[int, int] | None:
    keys = [month_key(point.date) for point in observations if point.date <= not_after]
    return max(keys) if keys else None


def ipca_factor_between_months(
    start: date, end: date, rates: dict[tuple[int, int], Decimal]
) -> tuple[Decimal | None, list[tuple[int, int]]]:
    """Factor from the purchasing power of start's month to end's month.

    A flow/cost is recorded in its transaction month. Inflation is therefore
    applied from the following competence through the reference competence.
    """
    start_month = month_key(start)
    end_month = month_key(end)
    if end_month <= start_month:
        return ONE, []

    factor = ONE
    missing = []
    current = next_month(start_month)
    while current <= end_month:
        rate = rates.get(current)
        if rate is None or rate <= Decimal("-100"):
            missing.append(current)
        else:
            factor *= ONE + rate / Decimal("100")
        current = next_month(current)
    if missing:
        return None, missing
    return factor, []


def format_competence(key: tuple[int, int]) -> str:
    return f"{key[1]:02d}/{key[0]}"


def equity_costs_corrected_by_ipca(
    operations: list, actions: list, reference_date: date,
    rates: dict[tuple[int, int], Decimal],
) -> dict[int, dict]:
    """Return current weighted-average cost basis by asset in reference-month BRL."""
    operations_by_asset: dict[int, list] = {}
    actions_by_asset: dict[int, list] = {}
    for operation in operations:
        if operation.data_operacao <= reference_date:
            operations_by_asset.setdefault(int(operation.ativo_id), []).append(operation)
    for action in actions:
        if action.data_evento <= reference_date:
            actions_by_asset.setdefault(int(action.ativo_id), []).append(action)

    result = {}
    for asset_id, asset_operations in operations_by_asset.items():
        state = {
            "quantity": ZERO, "cost": ZERO, "cost_original": ZERO,
            "bonificacao_custo_pendente": False, "month": None,
        }
        missing: set[tuple[int, int]] = set()

        def advance_to(target: tuple[int, int]) -> None:
            current = state["month"]
            if current is None:
                state["month"] = target
                return
            while current < target:
                current = next_month(current)
                if state["quantity"] > ZERO and state["cost"] > ZERO:
                    rate = rates.get(current)
                    if rate is None or rate <= Decimal("-100"):
                        missing.add(current)
                    else:
                        state["cost"] *= ONE + rate / Decimal("100")
                state["month"] = current

        history = ordered_history(
            asset_operations, actions_by_asset.get(asset_id, []), reference_date
        )
        for _, _, _, entry_type, entry, bonus_entitlement in history:
            advance_to(month_key(entry.data_evento if entry_type == "ACTION" else entry.data_operacao))
            if entry_type == "ACTION":
                apply_corporate_action(state, entry, bonus_entitlement)
                continue

            quantity = Decimal(str(entry.quantidade))
            amount = Decimal(str(entry.valor_total))
            exchange = Decimal(str(entry.cambio_brl)) if entry.cambio_brl is not None else ONE
            amount_brl = amount * exchange
            if entry.tipo == "COMPRA":
                state["quantity"] += quantity
                state["cost"] += amount_brl
                state["cost_original"] += amount
            elif state["quantity"] > ZERO and quantity <= state["quantity"]:
                sold_cost = state["cost"] / state["quantity"] * quantity
                state["quantity"] -= quantity
                state["cost"] -= sold_cost
                if state["quantity"] == ZERO:
                    state["cost"] = ZERO
                    state["cost_original"] = ZERO
                else:
                    state["cost_original"] *= state["quantity"] / (state["quantity"] + quantity)
            else:
                state["quantity"] -= quantity
                state["cost"] = ZERO
                state["cost_original"] = ZERO
                missing.add(month_key(entry.data_operacao))

        advance_to(month_key(reference_date))
        if state["quantity"] <= ZERO:
            continue
        reason = None
        if state["bonificacao_custo_pendente"]:
            reason = "Valor fiscal da bonificação não informado"
        elif missing:
            reason = "IPCA ausente nas competências: " + ", ".join(format_competence(key) for key in sorted(missing))
        result[asset_id] = {
            "quantidade": state["quantity"],
            "custo_economico_corrigido_brl": state["cost"] if reason is None else None,
            "completo": reason is None,
            "motivo": reason,
        }
    return result


def fixed_income_cost_corrected_by_ipca(
    movements: list, reference_date: date, rates: dict[tuple[int, int], Decimal],
) -> tuple[Decimal | None, str | None]:
    """Inflate remaining application lots into reference-month BRL."""
    from services.fixed_income_service import _open_lots

    active = [movement for movement in movements if movement.data_movimentacao <= reference_date]
    lots = _open_lots(active)
    total = ZERO
    missing = set()
    for lot in lots:
        cost = Decimal(str(lot["quantity"])) * Decimal(str(lot["price"]))
        factor, unavailable = ipca_factor_between_months(lot["date"], reference_date, rates)
        if factor is None:
            missing.update(unavailable)
        else:
            total += cost * factor
    if missing:
        return None, "IPCA ausente nas competências: " + ", ".join(format_competence(key) for key in sorted(missing))
    return total, None
