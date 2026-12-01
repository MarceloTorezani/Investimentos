import csv
import io
import unicodedata
from datetime import date, datetime, timedelta
from decimal import Decimal, InvalidOperation

from sqlalchemy import select

from config.database import get_session
from database.fixed_income_models import (
    RendaFixa, RendaFixaIndicador, RendaFixaMovimentacao,
    TesouroDiretoPreco,
)
from database.models import Usuario
from services.cash_service import rebuild_cash_ledger

ZERO = Decimal("0")
PRODUCTS = ("CDB", "LCI", "LCA", "CRI", "CRA", "Debênture", "Tesouro Direto", "Outro")
INDEXERS = ("% do CDI", "CDI+", "SELIC", "IPCA", "IPCA+", "Pré-fixado", "Outro")
MOVEMENT_TYPES = ("APLICACAO", "RESGATE", "JUROS", "AMORTIZACAO", "IMPOSTO")
INDICATORS = ("SELIC", "CDI", "IPCA")
EXEMPT_PRODUCTS = {"LCI", "LCA", "CRI", "CRA"}


def _require_admin(db, usuario_id: int) -> None:
    if not db.scalar(select(Usuario.id).where(Usuario.id == usuario_id, Usuario.ativo.is_(True), Usuario.eh_admin.is_(True))):
        raise PermissionError("Apenas um usuário administrador pode alterar os indicadores globais e os preços do Tesouro Direto.")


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


def _normalized(value: str) -> str:
    return "".join(ch for ch in unicodedata.normalize("NFKD", value.casefold()) if not unicodedata.combining(ch)).strip()


def _parse_brazilian_number(value: str) -> Decimal:
    raw = value.replace("R$", "").replace("\xa0", "").replace(" ", "").strip()
    if "," in raw:
        raw = raw.replace(".", "").replace(",", ".")
    return Decimal(raw)


def parse_treasury_csv(contents: bytes) -> list[dict]:
    """Parse Tesouro Direto's semicolon CSV (UTF-8 or Windows-1252)."""
    try:
        source = contents.decode("utf-8-sig")
        #if "�" in source:
        #    raise UnicodeError("invalid UTF-8 replacement character")
    except UnicodeError:
        source = contents.decode("cp1252")
    reader = csv.DictReader(io.StringIO(source), delimiter=";")
    if not reader.fieldnames:
        raise ValueError("O CSV não contém cabeçalho.")
    fields = {_normalized(field): field for field in reader.fieldnames if field}
    required = {
        "t�tulo": "titulo",
        "rendimento anual do t�tulo": "yield",
        "pre�o unit�rio de resgate": "price",
        "vencimento do t�tulo": "maturity",
    }
    missing = [label for normalized, label in required.items() if normalized not in fields]
    if missing:
        raise ValueError("Colunas não encontradas no CSV: " + ", ".join(missing))
    result = []
    for row in reader:
        title = (row.get(fields["t�tulo"]) or "").strip()
        if not title:
            continue
        price = _parse_brazilian_number(row.get(fields["pre�o unit�rio de resgate"]) or "")
        maturity_text = (row.get(fields["vencimento do t�tulo"]) or "").strip()
        maturity = datetime.strptime(maturity_text, "%d/%m/%Y").date() if maturity_text else None
        if price <= ZERO:
            raise ValueError(f"Preço de resgate inválido para {title}.")
        result.append({
            "titulo": title,
            "rendimento_anual": (row.get(fields["rendimento anual do t�tulo"]) or "").strip() or None,
            "preco_resgate": price,
            "vencimento": maturity,
        })
    if not result:
        raise ValueError("O CSV não possui linhas de títulos válidas.")
    return result


def import_treasury_csv(usuario_id: int, contents: bytes) -> tuple[bool, str]:
    try:
        rows = parse_treasury_csv(contents)
        with get_session() as db:
            _require_admin(db, usuario_id)
            now = datetime.now()
            for row in rows:
                db.add(TesouroDiretoPreco(
                    titulo=row["titulo"], rendimento_anual=row["rendimento_anual"],
                    preco_resgate=row["preco_resgate"], vencimento=row["vencimento"],
                    importado_em=now,
                ))
            db.commit()
        return True, f"{len(rows)} título(s) importado(s) para marcação a mercado."
    except Exception as exc:
        return False, str(exc)


def list_treasury_prices(usuario_id: int | None = None) -> list[TesouroDiretoPreco]:
    with get_session() as db:
        rows = db.scalars(select(TesouroDiretoPreco).order_by(
            TesouroDiretoPreco.titulo, TesouroDiretoPreco.importado_em.desc(), TesouroDiretoPreco.id.desc()
        )).all()
    if not rows:
        return []
    latest_import = max(row.importado_em for row in rows)
    latest: dict[str, TesouroDiretoPreco] = {}
    for row in rows:
        if row.importado_em == latest_import:
            latest.setdefault(row.titulo, row)
    return list(latest.values())


def list_indicator_periods(usuario_id: int | None = None) -> list[RendaFixaIndicador]:
    with get_session() as db:
        return list(db.scalars(select(RendaFixaIndicador).order_by(
            RendaFixaIndicador.indicador, RendaFixaIndicador.data_inicio
        )).all())


def create_indicator_period(usuario_id: int, *, indicador: str, data_inicio: date, data_fim: date, percentual) -> tuple[bool, str]:
    try:
        if indicador not in INDICATORS:
            raise ValueError("Indicador inválido.")
        if data_fim < data_inicio:
            raise ValueError("O fim do período não pode ser anterior ao início.")
        try:
            rate = Decimal(str(percentual))
        except (InvalidOperation, ValueError, TypeError):
            raise ValueError("Percentual inválido.")
        if not rate.is_finite():
            raise ValueError("Percentual inválido.")
        if rate <= Decimal("-100"):
            raise ValueError("O indicador precisa ser maior que -100%.")
        if indicador in {"CDI", "SELIC"} and rate < ZERO:
            raise ValueError("CDI e SELIC não podem ser negativos.")
        with get_session() as db:
            _require_admin(db, usuario_id)
            overlaps = db.scalars(select(RendaFixaIndicador).where(
                RendaFixaIndicador.indicador == indicador,
                RendaFixaIndicador.data_inicio <= data_fim,
                RendaFixaIndicador.data_fim >= data_inicio,
            )).all()
            if overlaps:
                return False, "O período se sobrepõe a outro registro global deste indicador."
            db.add(RendaFixaIndicador(
                indicador=indicador, data_inicio=data_inicio,
                data_fim=data_fim, percentual=rate,
            ))
            db.commit()
        return True, "Período global do indicador cadastrado."
    except Exception as exc:
        return False, str(exc)


def delete_indicator_period(usuario_id: int, indicator_id: int) -> tuple[bool, str]:
    try:
        with get_session() as db:
            _require_admin(db, usuario_id)
            row = db.scalar(select(RendaFixaIndicador).where(RendaFixaIndicador.id == indicator_id))
            if row is None:
                return False, "Período não encontrado."
            db.delete(row)
            db.commit()
        return True, "Período global do indicador excluído."
    except Exception as exc:
        return False, str(exc)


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


def _indicator_factor(indicator: str, start: date, end: date, records: list[RendaFixaIndicador]) -> Decimal:
    if end <= start:
        return Decimal("1")
    cursor = start + timedelta(days=1)
    relevant = sorted((r for r in records if r.indicador == indicator and r.data_fim >= cursor and r.data_inicio <= end), key=lambda r: r.data_inicio)
    factor = Decimal("1")
    for row in relevant:
        overlap_start = max(cursor, row.data_inicio)
        overlap_end = min(end, row.data_fim)
        if overlap_end < overlap_start:
            continue
        if row.data_inicio > cursor:
            raise ValueError(f"Há lacuna de {indicator} entre {cursor:%d/%m/%Y} e {row.data_inicio:%d/%m/%Y}.")
        if indicator in {"CDI", "SELIC"}:
            days = _business_days(overlap_start - timedelta(days=1), overlap_end)
            if days:
                factor *= (Decimal("1") + _d(row.percentual) / Decimal("100")) ** (Decimal(days) / Decimal("252"))
        else:
            full_days = Decimal(max((row.data_fim - row.data_inicio).days + 1, 1))
            covered_start = max(overlap_start, row.data_inicio)
            covered_end = min(overlap_end, row.data_fim)
            covered_days = Decimal(max((covered_end - covered_start).days + 1, 0))
            if covered_days:
                factor *= (Decimal("1") + _d(row.percentual) / Decimal("100")) ** (covered_days / full_days)
        cursor = overlap_end + timedelta(days=1)
        if cursor > end:
            break
    if cursor <= end:
        raise ValueError(f"Não há cobertura de {indicator} até {end:%d/%m/%Y}.")
    return factor


def return_factor(record: RendaFixa, start: date, end: date, indicators: list[RendaFixaIndicador]) -> Decimal:
    """Accrue benchmark-backed instruments using periods entered by the user."""
    if end <= start:
        return Decimal("1")
    indexer = record.indexador
    rate = _d(record.taxa_percentual)
    days = Decimal(_calendar_days(start, end))
    if indexer in {"Pré-fixado", "Outro"}:
        return (Decimal("1") + rate / Decimal("100")) ** (days / Decimal("365"))
    if indexer == "% do CDI":
        relevant = [r for r in indicators if r.indicador == "CDI"]
        # Scale each CDI annual rate by the title's CDI percentage.
        rows = [
            RendaFixaIndicador(
                indicador="CDI", data_inicio=r.data_inicio, data_fim=r.data_fim,
                percentual=_d(r.percentual) * (rate / Decimal("100")),
            ) for r in relevant
        ]
        return _indicator_factor("CDI", start, end, rows)
    if indexer == "CDI+":
        return _indicator_factor("CDI", start, end, indicators) * ((Decimal("1") + rate / Decimal("100")) ** (Decimal(_business_days(start, end)) / Decimal("252")))
    if indexer == "SELIC":
        multiplier = rate / Decimal("100") if rate > ZERO else Decimal("1")
        rows = [
            RendaFixaIndicador(
                indicador="SELIC", data_inicio=r.data_inicio, data_fim=r.data_fim,
                percentual=_d(r.percentual) * multiplier,
            ) for r in indicators if r.indicador == "SELIC"
        ]
        return _indicator_factor("SELIC", start, end, rows)
    if indexer == "IPCA":
        return _indicator_factor("IPCA", start, end, indicators)
    if indexer == "IPCA+":
        return _indicator_factor("IPCA", start, end, indicators) * ((Decimal("1") + rate / Decimal("100")) ** (days / Decimal("365")))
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


def _calculate_one(record: RendaFixa, movements: list[RendaFixaMovimentacao], indicators: list[RendaFixaIndicador], prices: dict[str, TesouroDiretoPreco], as_of: date) -> dict:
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
            "faltam_indicadores": False,
        }
    quote_date = None
    quote_price = None
    if record.produto == "Tesouro Direto":
        quote = prices.get(record.tesouro_titulo or "")
        if quote is None:
            gross_value = None
        else:
            gross_value = units * _d(quote.preco_resgate)
            quote_date = quote.importado_em.date()
            quote_price = _d(quote.preco_resgate)
    else:
        gross_value = ZERO
        for movement in movements:
            if movement.tipo == "APLICACAO":
                amount = _d(movement.valor)
                gross_value += amount * return_factor(record, movement.data_movimentacao, as_of, indicators)
            elif movement.tipo in {"RESGATE", "JUROS", "AMORTIZACAO"}:
                amount = _d(movement.valor)
                gross_value -= amount * return_factor(record, movement.data_movimentacao, as_of, indicators)
        gross_value = max(gross_value, ZERO)
        quote_price = gross_value / units if units > ZERO else ZERO
        quote_date = as_of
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
        indicators = db.scalars(select(RendaFixaIndicador).order_by(
            RendaFixaIndicador.indicador, RendaFixaIndicador.data_inicio
        )).all()
        quotes = db.scalars(select(TesouroDiretoPreco).where(
            TesouroDiretoPreco.importado_em < datetime.combine(as_of + timedelta(days=1), datetime.min.time()),
        ).order_by(TesouroDiretoPreco.importado_em.desc(), TesouroDiretoPreco.id.desc())).all()
        latest_batch = max((quote.importado_em for quote in quotes), default=None)
        latest_quotes: dict[str, TesouroDiretoPreco] = {}
        for quote in quotes:
            if latest_batch is not None and quote.importado_em == latest_batch:
                latest_quotes.setdefault(quote.titulo, quote)
        movement_map: dict[int, list[RendaFixaMovimentacao]] = {}
        for movement in movements:
            movement_map.setdefault(int(movement.renda_fixa_id), []).append(movement)
        result = []
        for record in records:
            try:
                result.append(_calculate_one(record, movement_map.get(int(record.id), []), indicators, latest_quotes, as_of))
            except ValueError as exc:
                result.append({
                    "registro": record, "movimentacoes": movement_map.get(int(record.id), []),
                    "quantidade": _current_units(movement_map.get(int(record.id), [])),
                    "preco_medio": _average_unit_cost(movement_map.get(int(record.id), [])),
                    "custo_posicao_brl": ZERO, "valor_bruto_brl": None,
                    "imposto_estimado_brl": None, "aliquota_ir": None,
                    "valor_mercado_brl": None, "resultado_nao_realizado_brl": None,
                    "aplicacoes": ZERO, "recebimentos": ZERO,
                    "impostos_pagos": ZERO, "resultado_fluxos_liquidos": ZERO,
                    "resultado_realizado_brl": _realized_result(movement_map.get(int(record.id), [])),
                    "preco_unitario_atual": None, "data_cotacao": None,
                    "faltam_indicadores": True, "calculation_error": str(exc),
                })
        return result


def create_fixed_income(
    usuario_id: int, *, descricao: str, produto: str, emissor: str | None,
    indexador: str, taxa_percentual, data_aplicacao: date, data_vencimento: date | None,
    liquidez: str, quantidade, preco_unitario, observacao: str | None = None,
    isento_ir: bool | None = None, tesouro_titulo: str | None = None,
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
        if produto == "Tesouro Direto" and not (tesouro_titulo or "").strip():
            raise ValueError("Selecione o título do Tesouro Direto no catálogo importado.")
        if produto == "Tesouro Direto" and indexador == "Outro":
            raise ValueError("Selecione o indexador indicado no arquivo importado.")
        if produto == "Debênture" and isento_ir is None:
            raise ValueError("Informe se a debênture é isenta de IR.")
        exempt = produto in EXEMPT_PRODUCTS or (produto == "Debênture" and bool(isento_ir))
        with get_session() as db:
            if produto == "Tesouro Direto":
                quote = db.scalar(select(TesouroDiretoPreco).where(
                    TesouroDiretoPreco.titulo == tesouro_titulo.strip(),
                ).order_by(TesouroDiretoPreco.importado_em.desc(), TesouroDiretoPreco.id.desc()))
                if quote is None:
                    raise ValueError("O título não existe no último arquivo importado. Importe o CSV antes de cadastrar a aplicação.")
            record = RendaFixa(
                usuario_id=usuario_id, descricao=description, produto=produto,
                emissor=emissor.strip() if emissor and emissor.strip() else None,
                indexador=indexador, taxa_percentual=rate,
                data_aplicacao=data_aplicacao, data_vencimento=data_vencimento,
                liquidez=liquidez, isento_ir=exempt,
                tesouro_titulo=tesouro_titulo.strip() if produto == "Tesouro Direto" else None,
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
        return True, "Movimentação registrada e caixa recalculado."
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
        return True, "Investimento e movimentações excluídos; caixa recalculado."
    except Exception as exc:
        message = str(exc)
        if "portfolio_snapshot_renda_fixa_items" in message or "FOREIGN KEY constraint failed" in message:
            message = "Este investimento aparece em snapshots salvos e não pode ser excluído para preservar o histórico."
        return False, message
