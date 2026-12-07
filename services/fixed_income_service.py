from bisect import bisect_right
from datetime import date, timedelta
from decimal import Decimal, InvalidOperation
import re
import unicodedata

from sqlalchemy import select

from config.database import get_session
from database.fixed_income_models import RendaFixa, RendaFixaMovimentacao
from services.brapi_fixed_income import (
    MacroObservation, TreasuryQuote, fetch_macro_series, list_treasury_quotes,
)
from services.cash_service import rebuild_cash_ledger

ZERO = Decimal("0")
PRODUCTS = ("CDB", "LCI", "LCA", "CRI", "CRA", "Debênture", "Tesouro Direto", "Outro")
INDEXERS = ("% do CDI", "CDI+", "SELIC", "IPCA", "IPCA+", "Pré-fixado", "Outro")
MOVEMENT_TYPES = ("APLICACAO", "RESGATE", "JUROS", "AMORTIZACAO", "IMPOSTO")
EXEMPT_PRODUCTS = {"LCI", "LCA", "CRI", "CRA"}


def _d(value) -> Decimal:
    return Decimal(str(value)) if value is not None else ZERO


def _number(value, label="Valor", *, allow_zero=False) -> Decimal:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError(f"{label} inválido.")
    if not number.is_finite() or (number < ZERO if allow_zero else number <= ZERO):
        comparator = "não pode ser negativo" if allow_zero else "deve ser maior que zero"
        raise ValueError(f"{label} {comparator}.")
    return number


def _calendar_days(start: date, end: date) -> int:
    return max((end - start).days, 0)


def _business_days(start: date, end: date) -> int:
    days = 0
    cursor = start + timedelta(days=1)
    while cursor <= end:
        if cursor.weekday() < 5:
            days += 1
        cursor += timedelta(days=1)
    return days


def _daily_macro_factor(
    observations: list[MacroObservation], start: date, end: date, multiplier: Decimal = Decimal("1")
) -> Decimal:
    if end <= start:
        return Decimal("1")
    points = sorted(observations, key=lambda point: point.date)
    point_dates = [point.date for point in points]
    if not points:
        raise ValueError("A BRAPI não retornou observações suficientes de SELIC/CDI para o período.")
    factor = Decimal("1")
    day = start + timedelta(days=1)
    while day <= end:
        if day.weekday() < 5:
            index = bisect_right(point_dates, day) - 1
            if index < 0:
                raise ValueError(f"Não há observação de SELIC/CDI anterior a {day:%d/%m/%Y}.")
            annual_rate = points[index].value * multiplier
            if annual_rate <= Decimal("-100"):
                raise ValueError("Taxa macroeconômica inválida recebida da BRAPI.")
            factor *= (Decimal("1") + annual_rate / Decimal("100")) ** (Decimal("1") / Decimal("252"))
        day += timedelta(days=1)
    return factor


def _monthly_ipca_factor(
    observations: list[MacroObservation], start: date, end: date
) -> tuple[Decimal, bool, bool]:
    if end <= start:
        return Decimal("1"), False, False
    rates = {(point.date.year, point.date.month): point for point in observations}
    first_day = start + timedelta(days=1)
    month = first_day.replace(day=1)
    factor = Decimal("1")
    estimated = False
    manual_projection = False
    while month <= end:
        if month.month == 12:
            next_month = date(month.year + 1, 1, 1)
        else:
            next_month = date(month.year, month.month + 1, 1)
        last_day = next_month - timedelta(days=1)
        covered_start = max(first_day, month)
        covered_end = min(end, last_day)
        point = rates.get((month.year, month.month))
        if point is None:
            raise ValueError(
                f"Não há IPCA publicado pela BRAPI nem projeção manual cadastrada para {month:%m/%Y}. "
                "Peça ao administrador para cadastrar a projeção mensal dessa competência."
            )
        rate = point.value
        if point.estimated:
            estimated = True
            manual_projection = manual_projection or point.source == "MANUAL"
        if rate <= Decimal("-100"):
            raise ValueError("IPCA inválido recebido da BRAPI.")
        covered_days = Decimal((covered_end - covered_start).days + 1)
        full_month_days = Decimal((last_day - month).days + 1)
        factor *= (Decimal("1") + rate / Decimal("100")) ** (covered_days / full_month_days)
        month = next_month
    return factor, estimated, manual_projection


def return_factor(
    record: RendaFixa, start: date, end: date, indicators: dict[str, list[MacroObservation]]
) -> tuple[Decimal, bool, bool]:
    """Accrue each application using published BRAPI or manual IPCA projections."""
    if end <= start:
        return Decimal("1"), False, False
    indexer = record.indexador
    rate = _d(record.taxa_percentual)
    days = Decimal(_calendar_days(start, end))
    if indexer in {"Pré-fixado", "Outro"}:
        return (Decimal("1") + rate / Decimal("100")) ** (days / Decimal("365")), False, False
    if indexer == "% do CDI":
        return _daily_macro_factor(indicators.get("cdi", []), start, end, rate / Decimal("100")), False, False
    if indexer == "CDI+":
        cdi = _daily_macro_factor(indicators.get("cdi", []), start, end)
        spread = (Decimal("1") + rate / Decimal("100")) ** (Decimal(_business_days(start, end)) / Decimal("252"))
        return cdi * spread, False, False
    if indexer == "SELIC":
        multiplier = rate / Decimal("100") if rate > ZERO else Decimal("1")
        return _daily_macro_factor(indicators.get("selic", []), start, end, multiplier), False, False
    if indexer == "IPCA":
        return _monthly_ipca_factor(indicators.get("ipca", []), start, end)
    if indexer == "IPCA+":
        ipca, estimated, projected = _monthly_ipca_factor(indicators.get("ipca", []), start, end)
        spread = (Decimal("1") + rate / Decimal("100")) ** (days / Decimal("365"))
        return ipca * spread, estimated, projected
    raise ValueError(f"O indexador {indexer} ainda não possui fórmula de cálculo definida.")


def ir_rate(days: int, *, exempt: bool) -> Decimal:
    if exempt:
        return ZERO
    if days <= 180:
        return Decimal("0.225")
    if days <= 360:
        return Decimal("0.20")
    if days <= 720:
        return Decimal("0.175")
    return Decimal("0.15")


def _open_lots(movements: list[RendaFixaMovimentacao]) -> list[dict]:
    applications = [m for m in movements if m.tipo == "APLICACAO"]
    total_quantity = sum((_d(m.quantidade) if m.quantidade is not None else Decimal("1") for m in applications), ZERO)
    total_cost = sum((_d(m.valor) for m in applications), ZERO)
    fallback_price = total_cost / total_quantity if total_quantity > ZERO else ZERO
    lots = []
    for movement in movements:
        if movement.tipo == "APLICACAO":
            quantity = _d(movement.quantidade) if movement.quantidade is not None else Decimal("1")
            price = _d(movement.preco_unitario) if movement.preco_unitario is not None else _d(movement.valor) / quantity
            lots.append({"quantity": quantity, "price": price, "date": movement.data_movimentacao})
        elif movement.tipo in {"RESGATE", "AMORTIZACAO"}:
            remaining = _d(movement.quantidade) if movement.quantidade is not None else (_d(movement.valor) / fallback_price if fallback_price > ZERO else ZERO)
            for lot in lots:
                removed = min(lot["quantity"], remaining)
                lot["quantity"] -= removed
                remaining -= removed
                if remaining <= ZERO:
                    break
    return [lot for lot in lots if lot["quantity"] > ZERO]


def _current_units(movements: list[RendaFixaMovimentacao]) -> Decimal:
    return sum((lot["quantity"] for lot in _open_lots(movements)), ZERO)


def _average_unit_cost(movements: list[RendaFixaMovimentacao]) -> Decimal:
    lots = _open_lots(movements)
    quantity = sum((lot["quantity"] for lot in lots), ZERO)
    cost = sum((lot["quantity"] * lot["price"] for lot in lots), ZERO)
    return cost / quantity if quantity > ZERO else ZERO


def _realized_result(movements: list[RendaFixaMovimentacao]) -> Decimal:
    lots = []
    result = ZERO
    for movement in movements:
        if movement.tipo == "APLICACAO":
            quantity = _d(movement.quantidade) if movement.quantidade is not None else Decimal("1")
            price = _d(movement.preco_unitario) if movement.preco_unitario is not None else _d(movement.valor) / quantity
            lots.append({"quantity": quantity, "price": price})
        elif movement.tipo == "JUROS":
            result += _d(movement.valor)
        elif movement.tipo == "IMPOSTO":
            result -= _d(movement.valor)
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
            result += _d(movement.valor) - basis
    return result


def _estimated_tax_on_position(record: RendaFixa, movements: list[RendaFixaMovimentacao], gain: Decimal, as_of: date) -> tuple[Decimal, Decimal]:
    if record.produto in EXEMPT_PRODUCTS:
        return ZERO, ZERO
    if record.produto == "Debênture" and record.isento_ir:
        return ZERO, ZERO
    lots = _open_lots(movements)
    amount = sum((lot["quantity"] * lot["price"] for lot in lots), ZERO)
    if not lots or amount <= ZERO or gain <= ZERO:
        return ZERO, ZERO
    weighted_days = sum((Decimal((as_of - lot["date"]).days) * lot["quantity"] * lot["price"] for lot in lots), ZERO) / amount
    rate = ir_rate(int(weighted_days), exempt=False)
    return gain * rate, rate


def _normalized_title(value: str | None) -> str:
    value = unicodedata.normalize("NFKD", (value or "").casefold())
    return re.sub(r"[^a-z0-9]", "", "".join(ch for ch in value if not unicodedata.combining(ch)))


def _treasury_quote_for_record(record: RendaFixa, quotes: dict[str, TreasuryQuote]) -> TreasuryQuote | None:
    if record.tesouro_symbol and record.tesouro_symbol in quotes:
        return quotes[record.tesouro_symbol]
    legacy_title = _normalized_title(record.tesouro_titulo)
    for quote in quotes.values():
        if legacy_title and legacy_title == _normalized_title(quote.titulo):
            return quote
    # Older CSV imports used a title label rather than BRAPI's stable symbol.
    candidates = [quote for quote in quotes.values() if record.data_vencimento and quote.maturity_date == record.data_vencimento]
    for quote in candidates:
        if _normalized_title(quote.bond_type) in legacy_title or legacy_title in _normalized_title(quote.bond_type):
            return quote
    return candidates[0] if len(candidates) == 1 else None


def _calculate_one(
    record: RendaFixa, movements: list[RendaFixaMovimentacao],
    indicators: dict[str, list[MacroObservation]], prices: dict[str, TreasuryQuote], as_of: date,
) -> dict:
    movements = [m for m in movements if m.data_movimentacao <= as_of]
    units = _current_units(movements)
    applications = sum((_d(m.valor) for m in movements if m.tipo == "APLICACAO"), ZERO)
    cash_receipts = sum((_d(m.valor) for m in movements if m.tipo in {"RESGATE", "JUROS", "AMORTIZACAO"}), ZERO)
    taxes_paid = sum((_d(m.valor) for m in movements if m.tipo == "IMPOSTO"), ZERO)
    average_cost = _average_unit_cost(movements)
    cost_basis = max(units * average_cost, ZERO)
    if units <= ZERO:
        return {
            "registro": record, "movimentacoes": movements,
            "quantidade": ZERO, "preco_medio": average_cost,
            "custo_posicao_brl": ZERO, "valor_bruto_brl": ZERO,
            "imposto_estimado_brl": ZERO, "aliquota_ir": ZERO,
            "valor_mercado_brl": ZERO, "resultado_nao_realizado_brl": ZERO,
            "aplicacoes": applications, "recebimentos": cash_receipts,
            "impostos_pagos": taxes_paid,
            "resultado_fluxos_liquidos": cash_receipts - taxes_paid,
            "resultado_realizado_brl": _realized_result(movements),
            "preco_unitario_atual": ZERO, "data_cotacao": as_of,
            "faltam_indicadores": False, "ipca_estimado": False, "ipca_projecao_manual": False,
        }
    quote_date = None
    quote_price = None
    treasury_quote = None
    if record.produto == "Tesouro Direto":
        treasury_quote = _treasury_quote_for_record(record, prices)
        market_unit_price = (treasury_quote.sell_price or treasury_quote.base_price) if treasury_quote else None
        if market_unit_price is None:
            gross_value = None
        else:
            gross_value = units * market_unit_price
            quote_date = treasury_quote.base_date
            quote_price = market_unit_price
    else:
        gross_value = ZERO
        ipca_estimated = False
        ipca_manual_projection = False
        for movement in movements:
            if movement.tipo == "APLICACAO":
                amount = _d(movement.valor)
                factor, estimated, projected = return_factor(record, movement.data_movimentacao, as_of, indicators)
                ipca_estimated = ipca_estimated or estimated
                ipca_manual_projection = ipca_manual_projection or projected
                gross_value += amount * factor
            elif movement.tipo in {"RESGATE", "JUROS", "AMORTIZACAO"}:
                amount = _d(movement.valor)
                factor, estimated, projected = return_factor(record, movement.data_movimentacao, as_of, indicators)
                ipca_estimated = ipca_estimated or estimated
                ipca_manual_projection = ipca_manual_projection or projected
                gross_value -= amount * factor
        gross_value = max(gross_value, ZERO)
        quote_price = gross_value / units if units > ZERO else ZERO
        quote_date = as_of
    if record.produto == "Tesouro Direto":
        ipca_estimated = False
        ipca_manual_projection = False
    if gross_value is None:
        net_value = None
        estimated_tax = None
        effective_rate = None
    else:
        taxable_gain = max(gross_value - cost_basis, ZERO)
        estimated_tax, effective_rate = _estimated_tax_on_position(record, movements, taxable_gain, as_of)
        net_value = max(gross_value - estimated_tax, ZERO)
    return {
        "registro": record, "movimentacoes": movements,
        "quantidade": units, "preco_medio": average_cost,
        "custo_posicao_brl": cost_basis, "valor_bruto_brl": gross_value,
        "imposto_estimado_brl": estimated_tax, "aliquota_ir": effective_rate,
        "valor_mercado_brl": net_value,
        "resultado_nao_realizado_brl": (net_value - cost_basis) if net_value is not None else None,
        "aplicacoes": applications, "recebimentos": cash_receipts,
        "impostos_pagos": taxes_paid,
        "resultado_fluxos_liquidos": cash_receipts - taxes_paid,
        "resultado_realizado_brl": _realized_result(movements),
        "preco_unitario_atual": quote_price, "data_cotacao": quote_date,
        "faltam_indicadores": gross_value is None and record.produto != "Tesouro Direto",
        "ipca_estimado": ipca_estimated,
        "ipca_projecao_manual": ipca_manual_projection,
        "tesouro_symbol_calculado": treasury_quote.symbol if treasury_quote else record.tesouro_symbol,
        "tesouro_titulo_calculado": treasury_quote.titulo if treasury_quote else record.tesouro_titulo,
    }


def list_fixed_income(usuario_id: int, as_of: date | None = None) -> list[dict]:
    as_of = as_of or date.today()
    with get_session() as db:
        records = db.scalars(select(RendaFixa).where(
            RendaFixa.usuario_id == usuario_id,
        ).order_by(RendaFixa.data_aplicacao, RendaFixa.id)).all()
        movements = db.scalars(select(RendaFixaMovimentacao).where(
            RendaFixaMovimentacao.usuario_id == usuario_id,
        ).order_by(RendaFixaMovimentacao.data_movimentacao, RendaFixaMovimentacao.id)).all()
        movement_map: dict[int, list[RendaFixaMovimentacao]] = {}
        for movement in movements:
            movement_map.setdefault(int(movement.renda_fixa_id), []).append(movement)

    indexed_records = [record for record in records if record.indexador in {"% do CDI", "CDI+", "SELIC", "IPCA", "IPCA+"}]
    symbols = set()
    if any(record.indexador in {"% do CDI", "CDI+"} for record in indexed_records):
        symbols.add("cdi")
    if any(record.indexador == "SELIC" for record in indexed_records):
        symbols.add("selic")
    if any(record.indexador in {"IPCA", "IPCA+"} for record in indexed_records):
        symbols.add("ipca")
    macro_data: dict[str, list[MacroObservation]] = {}
    macro_error = None
    if symbols:
        earliest = min(record.data_aplicacao for record in indexed_records) - timedelta(days=30)
        try:
            macro_data = fetch_macro_series(symbols, earliest, as_of)
        except Exception as exc:
            macro_error = f"Não foi possível consultar os indicadores macroeconômicos: {exc}"

    treasury_error = None
    treasury_quotes: dict[str, TreasuryQuote] = {}
    if any(record.produto == "Tesouro Direto" for record in records):
        try:
            treasury_quotes = {quote.symbol: quote for quote in list_treasury_quotes()}
        except Exception as exc:
            treasury_error = f"Não foi possível consultar preços do Tesouro Direto na BRAPI: {exc}"

    result = []
    for record in records:
        record_movements = movement_map.get(int(record.id), [])
        error = treasury_error if record.produto == "Tesouro Direto" else macro_error if record in indexed_records else None
        try:
            if error:
                raise ValueError(error)
            result.append(_calculate_one(record, record_movements, macro_data, treasury_quotes, as_of))
        except Exception as exc:
            result.append({
                "registro": record, "movimentacoes": record_movements,
                "quantidade": _current_units(record_movements),
                "preco_medio": _average_unit_cost(record_movements),
                "custo_posicao_brl": ZERO, "valor_bruto_brl": None,
                "imposto_estimado_brl": None, "aliquota_ir": None,
                "valor_mercado_brl": None, "resultado_nao_realizado_brl": None,
                "aplicacoes": ZERO, "recebimentos": ZERO,
                "impostos_pagos": ZERO, "resultado_fluxos_liquidos": ZERO,
                "resultado_realizado_brl": _realized_result(record_movements),
                "preco_unitario_atual": None, "data_cotacao": None,
                "faltam_indicadores": record.produto != "Tesouro Direto",
                "ipca_estimado": False, "ipca_projecao_manual": False, "calculation_error": str(exc),
            })
    return result


def create_fixed_income(
    usuario_id: int, *, descricao: str, produto: str, emissor: str | None,
    indexador: str, taxa_percentual, data_aplicacao: date, data_vencimento: date | None,
    liquidez: str, quantidade, preco_unitario, observacao: str | None = None,
    isento_ir: bool | None = None, tesouro_titulo: str | None = None,
    tesouro_symbol: str | None = None,
) -> tuple[bool, str]:
    try:
        description = descricao.strip()
        if not description:
            raise ValueError("Informe a identificação do investimento.")
        if produto not in PRODUCTS or indexador not in INDEXERS:
            raise ValueError("Produto ou indexador inválido.")
        if data_aplicacao > date.today():
            raise ValueError("A data da aplicação não pode ser futura.")
        if data_vencimento and data_vencimento < data_aplicacao:
            raise ValueError("O vencimento não pode ser anterior à aplicação.")
        qty = _number(quantidade, "Quantidade")
        price = _number(preco_unitario, "Preço unitário")
        amount = qty * price
        rate = None if taxa_percentual in (None, "") else _number(taxa_percentual, "Taxa", allow_zero=True)
        if indexador in {"% do CDI", "Pré-fixado", "Outro"} and (rate is None or rate <= ZERO):
            raise ValueError(f"Informe uma taxa positiva para o indexador {indexador}.")
        if produto == "Tesouro Direto" and not (tesouro_symbol or "").strip():
            raise ValueError("Selecione um título válido no catálogo atual da BRAPI.")
        if produto == "Debênture" and isento_ir is None:
            raise ValueError("Informe se a debênture é isenta de IR.")
        exempt = produto in EXEMPT_PRODUCTS or (produto == "Debênture" and bool(isento_ir))
        with get_session() as db:
            record = RendaFixa(
                usuario_id=usuario_id, descricao=description, produto=produto,
                emissor=emissor.strip() if emissor and emissor.strip() else None,
                indexador=indexador, taxa_percentual=rate,
                data_aplicacao=data_aplicacao, data_vencimento=data_vencimento,
                liquidez=liquidez, isento_ir=exempt,
                tesouro_titulo=tesouro_titulo.strip() if produto == "Tesouro Direto" else None,
                tesouro_symbol=tesouro_symbol.strip() if produto == "Tesouro Direto" else None,
                valor_atual_liquido=amount,
                observacao=observacao.strip() if observacao and observacao.strip() else None,
            )
            db.add(record)
            db.flush()
            db.add(RendaFixaMovimentacao(
                usuario_id=usuario_id, renda_fixa_id=record.id, tipo="APLICACAO",
                data_movimentacao=data_aplicacao, valor=amount,
                quantidade=qty, preco_unitario=price, observacao="Aplicação inicial",
            ))
            rebuild_cash_ledger(db, usuario_id)
            db.commit()
        return True, "Investimento de renda fixa cadastrado."
    except Exception as exc:
        return False, str(exc)


def update_debenture_exemption(usuario_id: int, renda_fixa_id: int, isento: bool) -> tuple[bool, str]:
    with get_session() as db:
        record = db.scalar(select(RendaFixa).where(
            RendaFixa.id == renda_fixa_id,
            RendaFixa.usuario_id == usuario_id,
            RendaFixa.produto == "Debênture",
        ))
        if record is None:
            return False, "Debênture não encontrada."
        record.isento_ir = bool(isento)
        db.commit()
    return True, "Regime de isenção atualizado."


def _available_units(db, usuario_id: int, renda_fixa_id: int) -> Decimal:
    rows = db.scalars(select(RendaFixaMovimentacao).where(
        RendaFixaMovimentacao.usuario_id == usuario_id,
        RendaFixaMovimentacao.renda_fixa_id == renda_fixa_id,
    )).all()
    return _current_units(rows)


def add_fixed_income_movement(usuario_id: int, renda_fixa_id: int, *, tipo: str, data_movimentacao: date, valor=None, quantidade=None, preco_unitario=None, observacao: str | None = None) -> tuple[bool, str]:
    try:
        if tipo not in MOVEMENT_TYPES:
            raise ValueError("Movimentação inválida.")
        if data_movimentacao > date.today():
            raise ValueError("A data não pode ser futura.")
        with get_session() as db:
            record = db.scalar(select(RendaFixa).where(
                RendaFixa.id == renda_fixa_id, RendaFixa.usuario_id == usuario_id,
            ))
            if record is None:
                return False, "Investimento não encontrado."
            if data_movimentacao < record.data_aplicacao:
                raise ValueError("A data da movimentação é anterior à aplicação inicial.")
            if record.data_vencimento and data_movimentacao > record.data_vencimento:
                raise ValueError("A data da movimentação é posterior ao vencimento.")
            qty = None
            unit_price = None
            if tipo == "APLICACAO":
                qty = _number(quantidade, "Quantidade")
                unit_price = _number(preco_unitario, "Preço unitário")
                amount = qty * unit_price
            elif tipo in {"AMORTIZACAO", "RESGATE"}:
                qty = _number(quantidade, "Quantidade amortizada/resgatada")
                if qty > _available_units(db, usuario_id, renda_fixa_id):
                    raise ValueError("A quantidade supera a posição disponível.")
                amount = _number(valor, "Valor recebido")
            else:
                amount = _number(valor, "Valor")
            movement = RendaFixaMovimentacao(
                usuario_id=usuario_id, renda_fixa_id=renda_fixa_id, tipo=tipo,
                data_movimentacao=data_movimentacao, valor=amount,
                quantidade=qty, preco_unitario=unit_price,
                observacao=observacao.strip() if observacao and observacao.strip() else None,
            )
            db.add(movement)
            rebuild_cash_ledger(db, usuario_id)
            db.commit()
        return True, "Movimentação registrada e fluxos pareados recalculados."
    except Exception as exc:
        return False, str(exc)


def delete_fixed_income(usuario_id: int, renda_fixa_id: int) -> tuple[bool, str]:
    try:
        with get_session() as db:
            record = db.scalar(select(RendaFixa).where(
                RendaFixa.id == renda_fixa_id, RendaFixa.usuario_id == usuario_id,
            ))
            if record is None:
                return False, "Investimento não encontrado."
            db.delete(record)
            db.flush()
            rebuild_cash_ledger(db, usuario_id)
            db.commit()
        return True, "Investimento e movimentações excluídos; fluxos pareados reconstruídos."
    except Exception as exc:
        message = str(exc)
        if "portfolio_snapshot_renda_fixa_items" in message or "FOREIGN KEY constraint failed" in message:
            message = "Este investimento aparece em snapshots salvos e não pode ser excluído para preservar o histórico."
        return False, message
