from datetime import date
from decimal import Decimal, ROUND_DOWN

ZERO = Decimal("0")


def _d(value) -> Decimal:
    return Decimal(str(value)) if value is not None else ZERO


def apply_corporate_action(state: dict, action, bonus_entitlement: Decimal | None = None) -> None:
    """Adjust quantity and tax cost when an event becomes effective."""
    old_quantity = _d(state.get("quantidade", state.get("quantity")))
    factor = _d(action.fator)
    if factor <= ZERO:
        return
    key = "quantidade" if "quantidade" in state else "quantity"
    cost_key = "custo_posicao_brl" if "custo_posicao_brl" in state else "cost"
    new_quantity = old_quantity * factor
    if action.tipo == "BONIFICACAO":
        entitled_quantity = old_quantity if bonus_entitlement is None else _d(bonus_entitlement)
        theoretical_bonus_quantity = entitled_quantity * (factor - Decimal("1"))
        # B3 bonificações credit whole shares. Discard any fractional remainder.
        bonus_quantity = theoretical_bonus_quantity.to_integral_value(rounding=ROUND_DOWN)
        new_quantity = old_quantity + bonus_quantity
        unit_cost = action.valor_custo_unitario
        if unit_cost is None:
            if bonus_quantity > ZERO:
                state["bonificacao_custo_pendente"] = True
        else:
            state[cost_key] = _d(state.get(cost_key)) + bonus_quantity * _d(unit_cost) * _d(action.cambio_brl or 1)
            original_cost_key = "custo_posicao_original" if "custo_posicao_original" in state else "cost_original" if "cost_original" in state else None
            if original_cost_key:
                state[original_cost_key] = _d(state.get(original_cost_key)) + bonus_quantity * _d(unit_cost)
    state[key] = new_quantity


def ordered_history(operations: list, actions: list, as_of: date | None = None):
    operations_by_date: dict[date, list] = {}
    actions_by_date: dict[date, list] = {}
    bonuses_by_com: dict[date, list] = {}
    for action in actions:
        if as_of is None or action.data_evento <= as_of:
            actions_by_date.setdefault(action.data_evento, []).append(action)
            if action.tipo == "BONIFICACAO" and action.data_com and action.data_com <= action.data_evento:
                bonuses_by_com.setdefault(action.data_com, []).append(action)
    for operation in operations:
        if as_of is None or operation.data_operacao <= as_of:
            operations_by_date.setdefault(operation.data_operacao, []).append(operation)

    dates = sorted(set(operations_by_date) | set(actions_by_date) | set(bonuses_by_com))
    tracker = {"quantity": ZERO, "cost": ZERO}
    entitlements: dict[int, Decimal] = {}
    entries = []
    for day in dates:
        day_actions = sorted(actions_by_date.get(day, []), key=lambda item: int(item.id or 0))
        same_day_com_bonus_ids = {
            int(action.id) for action in day_actions
            if action.tipo == "BONIFICACAO" and action.data_com == day
        }
        for action in day_actions:
            if int(action.id) in same_day_com_bonus_ids:
                continue
            bonus_entitlement = entitlements.get(int(action.id)) if action.tipo == "BONIFICACAO" else None
            entries.append((day, 0, int(action.id or 0), "ACTION", action, bonus_entitlement))
            apply_corporate_action(tracker, action, bonus_entitlement)

        for operation in sorted(operations_by_date.get(day, []), key=lambda item: int(item.id or 0)):
            entries.append((day, 1, int(operation.id or 0), "OPERATION", operation, None))
            quantity = _d(operation.quantidade)
            tracker["quantity"] += quantity if operation.tipo == "COMPRA" else -quantity

        # A same-day COM/EX bonus becomes effective after the COM-date trades.
        for action in day_actions:
            if int(action.id) in same_day_com_bonus_ids:
                entitlement = max(_d(tracker["quantity"]), ZERO)
                entries.append((day, 2, int(action.id or 0), "ACTION", action, entitlement))
                apply_corporate_action(tracker, action, entitlement)

        for action in bonuses_by_com.get(day, []):
            if action.data_evento > day:
                entitlements[int(action.id)] = max(_d(tracker["quantity"]), ZERO)
    return entries


def quantity_after_history(operations: list, actions: list, as_of: date | None = None,
                           exclude_operation_id: int | None = None) -> Decimal:
    state = {"quantity": ZERO, "cost": ZERO}
    history = operations
    if exclude_operation_id is not None:
        history = [operation for operation in operations if int(operation.id) != exclude_operation_id]
    for _, _, _, entry_type, entry, bonus_entitlement in ordered_history(history, actions, as_of):
        if entry_type == "ACTION":
            apply_corporate_action(state, entry, bonus_entitlement)
            continue
        quantity = _d(entry.quantidade)
        state["quantity"] += quantity if entry.tipo == "COMPRA" else -quantity
    return max(_d(state["quantity"]), ZERO)
