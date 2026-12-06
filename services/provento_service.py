from datetime import date
from decimal import Decimal, InvalidOperation

from sqlalchemy import desc, func, select
from sqlalchemy.orm import joinedload

from config.database import get_session
from database.investment_models import Ativo, Operacao
from database.proventos_models import Provento, ReinvestimentoProvento
from database.sync_models import ProventoSyncAudit
from services.provento_tax import calculate_tax, prescribed_tax_rate, resolve_provento_dates
from services.cash_service import rebuild_cash_ledger, sync_provento_movement, sync_reinvestment_movement

PROVENTO_TYPES = {
    "DIVIDENDO": "Dividendo",
    "JCP": "JCP",
    "RENDIMENTO_FII": "Rendimento FII",
    "AMORTIZACAO": "Amortização",
    "OUTRO": "Outro",
}


def _d(value) -> Decimal:
    return Decimal(str(value)) if value is not None else Decimal("0")


def proventos_receivable_value(
    items: list[Provento], reference_date: date, usd_brl: Decimal | None = None,
) -> dict[str, Decimal | int | bool]:
    """Value eligible unpaid distributions at the reference date.

    The COM date must have passed. Paid amounts stop being receivables on their
    payment date; pending USD amounts are converted at the valuation-date rate.
    """
    amount_brl = Decimal("0")
    amount_usd = Decimal("0")
    count = 0
    without_tax = 0
    without_fx = 0
    for item in items:
        if item.data_com is None or item.data_com >= reference_date:
            continue
        already_paid = (
            item.status == "PAGO"
            and item.data_pagamento is not None
            and item.data_pagamento <= reference_date
        )
        if already_paid:
            continue
        count += 1
        if not item.imposto_confirmado:
            without_tax += 1
            continue
        net = _d(item.valor_liquido)
        currency = (item.moeda or "BRL").upper()
        if currency == "BRL":
            amount_brl += net
        elif currency == "USD":
            amount_usd += net
            if usd_brl is not None and usd_brl > 0:
                amount_brl += net * usd_brl
            else:
                without_fx += 1
        elif item.valor_liquido_brl is not None:
            amount_brl += _d(item.valor_liquido_brl)
        else:
            without_fx += 1
    return {
        "valor_brl": amount_brl,
        "valor_usd": amount_usd,
        "quantidade": count,
        "sem_imposto_confirmado": without_tax,
        "sem_cambio": without_fx,
        "completo": without_tax == 0 and without_fx == 0,
    }


def _positive(value, label):
    try:
        v = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError(f"{label} inválido.")
    if v <= 0:
        raise ValueError(f"{label} deve ser maior que zero.")
    return v


def _historical_fx(payment_date: date | None) -> Decimal | None:
    if not payment_date:
        return None
    try:
        from dotenv import load_dotenv
        import os
        from services.provento_sync_service import BrapiProventoProvider

        load_dotenv()
        return BrapiProventoProvider.historical_usd_brl(
            payment_date,
            os.getenv("BRAPI_BASE_URL", "https://brapi.dev"),
            os.getenv("BRAPI_API_KEY", "").strip(),
            int(os.getenv("BRAPI_TIMEOUT", "15")),
        )
    except Exception:
        return None


def get_user_assets(usuario_id: int) -> list[Ativo]:
    with get_session() as db:
        return list(db.scalars(
            select(Ativo)
            .join(Operacao, Operacao.ativo_id == Ativo.id)
            .where(Operacao.usuario_id == usuario_id)
            .distinct()
            .order_by(Ativo.codigo.asc())
        ).all())


def create_provento(
    usuario_id: int,
    ativo_id: int,
    tipo: str,
    data_com,
    data_ex,
    data_pagamento: date,
    quantidade_base,
    valor_por_unidade,
    valor_bruto,
    imposto,
    observacao: str | None,
) -> tuple[bool, str]:
    try:
        if tipo not in PROVENTO_TYPES:
            raise ValueError("Tipo de provento inválido.")
        if data_pagamento > date.today():
            raise ValueError("A data de pagamento não pode ser futura para um provento já recebido.")
        if data_com and data_ex and data_ex < data_com:
            raise ValueError("A data ex não pode ser anterior à data com.")
        if data_ex and data_pagamento < data_ex:
            raise ValueError("A data de pagamento não pode ser anterior à data ex.")

        qtd = _positive(quantidade_base, "Quantidade-base") if quantidade_base not in (None, "", 0) else None
        rate = _positive(valor_por_unidade, "Valor por unidade") if valor_por_unidade not in (None, "", 0) else None
        bruto = _positive(valor_bruto, "Valor bruto")
        supplied_tax = Decimal("0") if imposto in (None, "") else Decimal(str(imposto))
        if supplied_tax < 0:
            raise ValueError("Imposto não pode ser negativo.")

        with get_session() as db:
            ativo = db.scalar(
                select(Ativo).join(Operacao, Operacao.ativo_id == Ativo.id).where(
                    Ativo.id == ativo_id, Operacao.usuario_id == usuario_id
                )
            )
            if not ativo:
                return False, "Ativo não encontrado na carteira do usuário."
            data_com, data_ex = resolve_provento_dates(data_com, data_ex, ativo.mercado)
            if data_com and data_ex and data_ex < data_com:
                raise ValueError("A data ex não pode ser anterior à data com.")
            if data_ex and data_pagamento < data_ex:
                raise ValueError("A data de pagamento não pode ser anterior à data ex.")
            tax_rate = prescribed_tax_rate(ativo.tipo, tipo, data_com)
            if ativo.tipo == "ACAO" and tipo == "JCP" and tax_rate is None:
                raise ValueError("Informe a Data COM ou a Data EX para determinar a alíquota do JCP.")
            if tax_rate is None and supplied_tax > bruto:
                raise ValueError("Imposto não pode ser maior que o valor bruto.")
            imp = calculate_tax(bruto, tax_rate) if tax_rate is not None else supplied_tax
            liquido = bruto - imp
            currency = ativo.moeda or "BRL"
            fx = Decimal("1") if currency == "BRL" else _historical_fx(data_pagamento)
            note = observacao.strip() if observacao else None
            if tax_rate is not None:
                rule_note = f"Imposto calculado pela regra configurada: {tax_rate * 100:.2f}%."
                note = f"{note} {rule_note}" if note else rule_note
            provento = Provento(
                usuario_id=usuario_id,
                ativo_id=ativo_id,
                tipo=tipo,
                data_com=data_com,
                data_ex=data_ex,
                data_pagamento=data_pagamento,
                quantidade_base=qtd,
                valor_por_unidade=rate,
                valor_bruto=bruto,
                imposto=imp,
                valor_liquido=liquido,
                moeda=currency,
                cambio_brl=fx,
                valor_bruto_brl=bruto * fx if fx else None,
                imposto_brl=imp * fx if fx else None,
                valor_liquido_brl=liquido * fx if fx else None,
                imposto_confirmado=True,
                observacao=note,
                origem="MANUAL",
            )
            db.add(provento)
            db.flush()
            sync_provento_movement(db, provento)
            db.commit()
        return True, f"{PROVENTO_TYPES[tipo]} de {ativo.codigo} registrado com sucesso."
    except Exception as exc:
        return False, f"Não foi possível registrar o provento: {exc}"


def list_proventos(usuario_id: int, limit: int = 500) -> list[Provento]:
    with get_session() as db:
        return list(db.scalars(
            select(Provento)
            .options(joinedload(Provento.ativo))
            .where(Provento.usuario_id == usuario_id)
            .order_by(desc(Provento.data_pagamento), desc(Provento.id))
            .limit(limit)
        ).all())


def get_provento(usuario_id: int, provento_id: int) -> Provento | None:
    with get_session() as db:
        return db.scalar(select(Provento).options(joinedload(Provento.ativo)).where(
            Provento.id == provento_id, Provento.usuario_id == usuario_id
        ))


def update_provento(usuario_id: int, provento_id: int, **fields) -> tuple[bool, str]:
    try:
        with get_session() as db:
            provento = db.scalar(select(Provento).options(joinedload(Provento.ativo)).where(
                Provento.id == provento_id, Provento.usuario_id == usuario_id
            ))
            if not provento:
                return False, "Provento não encontrado."
            bruto = _positive(fields["valor_bruto"], "Valor bruto")
            supplied_tax = Decimal(str(fields.get("imposto", 0) or 0))
            if supplied_tax < 0:
                return False, "Imposto inválido."
            data_com, data_ex = resolve_provento_dates(
                fields.get("data_com"), fields.get("data_ex"), provento.ativo.mercado
            )
            if data_com and data_ex and data_ex < data_com:
                return False, "A data ex não pode ser anterior à data com."
            tipo = fields["tipo"]
            tax_rate = prescribed_tax_rate(provento.ativo.tipo, tipo, data_com)
            if provento.ativo.tipo == "ACAO" and tipo == "JCP" and tax_rate is None:
                return False, "Informe a Data COM ou a Data EX para determinar a alíquota do JCP."
            if tax_rate is None and supplied_tax > bruto:
                return False, "Imposto inválido."
            imposto = calculate_tax(bruto, tax_rate) if tax_rate is not None else supplied_tax
            payment_date = fields.get("data_pagamento")
            status = fields.get("status", "PAGO")
            if status not in {"PAGO", "PENDENTE"}:
                return False, "Status do provento inválido."
            if status == "PAGO" and (not payment_date or payment_date > date.today()):
                return False, "Provento pago precisa ter data de pagamento até hoje."
            if data_ex and payment_date and payment_date < data_ex:
                return False, "A data de pagamento não pode ser anterior à data ex."
            provento.tipo = tipo
            provento.data_com = data_com
            provento.data_ex = data_ex
            provento.data_pagamento = fields["data_pagamento"]
            provento.quantidade_base = fields.get("quantidade_base")
            provento.valor_por_unidade = fields.get("valor_por_unidade")
            provento.valor_bruto = bruto
            provento.imposto = imposto
            provento.valor_liquido = bruto - imposto
            confirmed = True if tax_rate is not None else bool(fields.get("imposto_confirmado", provento.imposto_confirmado))
            provento.imposto_confirmado = confirmed
            provento.status = status
            provento.moeda = provento.ativo.moeda or provento.moeda
            if provento.moeda == "BRL":
                provento.cambio_brl = Decimal("1")
                provento.valor_bruto_brl = bruto
                provento.imposto_brl = imposto if confirmed else None
                provento.valor_liquido_brl = (bruto - imposto) if confirmed else None
            else:
                fx = _historical_fx(payment_date) or _d(provento.cambio_brl)
                provento.cambio_brl = fx if fx else None
                provento.valor_bruto_brl = bruto * fx if fx else None
                provento.imposto_brl = imposto * fx if fx and confirmed else None
                provento.valor_liquido_brl = (bruto - imposto) * fx if fx and confirmed else None
            provento.observacao = fields.get("observacao")
            sync_provento_movement(db, provento)
            db.commit()
        return True, "Provento atualizado com sucesso."
    except Exception as exc:
        return False, f"Não foi possível atualizar o provento: {exc}"


def delete_provento(usuario_id: int, provento_id: int) -> tuple[bool, str]:
    try:
        with get_session() as db:
            provento = db.scalar(select(Provento).where(
                Provento.id == provento_id, Provento.usuario_id == usuario_id
            ))
            if not provento:
                return False, "Provento não encontrado."
            reinvestido = db.scalar(select(func.coalesce(func.sum(ReinvestimentoProvento.valor_reinvestido), 0)).where(
                ReinvestimentoProvento.usuario_id == usuario_id,
                ReinvestimentoProvento.provento_id == provento_id,
            )) or 0
            if _d(reinvestido) > 0:
                return False, "Não é possível excluir um provento que já possui reinvestimentos. Exclua primeiro os reinvestimentos vinculados."
            db.delete(provento)
            db.flush()
            rebuild_cash_ledger(db, usuario_id)
            db.commit()
        return True, "Provento excluído com sucesso."
    except Exception as exc:
        return False, f"Não foi possível excluir o provento: {exc}"


def get_reinvested_total(usuario_id: int, provento_id: int) -> Decimal:
    with get_session() as db:
        value = db.scalar(select(func.coalesce(func.sum(ReinvestimentoProvento.valor_reinvestido), 0)).where(
            ReinvestimentoProvento.usuario_id == usuario_id,
            ReinvestimentoProvento.provento_id == provento_id,
        )) or 0
        return _d(value)


def list_reinvestments(usuario_id: int, limit: int = 500) -> list[ReinvestimentoProvento]:
    with get_session() as db:
        return list(db.scalars(
            select(ReinvestimentoProvento)
            .options(joinedload(ReinvestimentoProvento.provento).joinedload(Provento.ativo))
            .where(ReinvestimentoProvento.usuario_id == usuario_id)
            .order_by(desc(ReinvestimentoProvento.data_reinvestimento), desc(ReinvestimentoProvento.id))
            .limit(limit)
        ).all())


def list_buy_operations(usuario_id: int, limit: int = 500) -> list[Operacao]:
    with get_session() as db:
        return list(db.scalars(
            select(Operacao)
            .options(joinedload(Operacao.ativo))
            .where(Operacao.usuario_id == usuario_id, Operacao.tipo == "COMPRA")
            .order_by(desc(Operacao.data_operacao), desc(Operacao.id))
            .limit(limit)
        ).all())


def create_reinvestment(
    usuario_id: int,
    provento_id: int,
    data_reinvestimento: date,
    valor_reinvestido,
    operacao_id: int | None = None,
    observacao: str | None = None,
) -> tuple[bool, str]:
    try:
        value = _positive(valor_reinvestido, "Valor reinvestido")
        if data_reinvestimento > date.today():
            raise ValueError("A data do reinvestimento não pode ser futura.")
        with get_session() as db:
            provento = db.scalar(select(Provento).where(
                Provento.id == provento_id, Provento.usuario_id == usuario_id
            ))
            if not provento:
                return False, "Provento não encontrado."
            if provento.status != "PAGO":
                return False, "Somente proventos pagos podem ser reinvestidos."
            if not provento.imposto_confirmado or provento.valor_liquido_brl is None:
                return False, "Confirme o imposto e a conversão histórica para BRL antes de reinvestir este provento."
            already = db.scalar(select(func.coalesce(func.sum(ReinvestimentoProvento.valor_reinvestido), 0)).where(
                ReinvestimentoProvento.usuario_id == usuario_id,
                ReinvestimentoProvento.provento_id == provento_id,
            )) or 0
            available = _d(provento.valor_liquido_brl) - _d(already)
            if value > available:
                return False, f"Valor excede o provento líquido disponível. Disponível: R$ {available:,.2f}."

            if operacao_id is not None:
                op = db.scalar(select(Operacao).where(
                    Operacao.id == operacao_id,
                    Operacao.usuario_id == usuario_id,
                    Operacao.tipo == "COMPRA",
                ))
                if not op:
                    return False, "Operação de compra vinculada não encontrada."
                operacao_valor_brl = _d(op.valor_total) * (_d(op.cambio_brl) or Decimal("1"))
                if value > operacao_valor_brl:
                    return False, "O reinvestimento não pode exceder o valor da operação de compra vinculada."

            reinv = ReinvestimentoProvento(
                usuario_id=usuario_id,
                provento_id=provento_id,
                operacao_id=operacao_id,
                data_reinvestimento=data_reinvestimento,
                valor_reinvestido=value,
                observacao=observacao.strip() if observacao else None,
            )
            db.add(reinv)
            db.flush()
            sync_reinvestment_movement(db, reinv)
            db.commit()
        return True, "Reinvestimento registrado com sucesso."
    except Exception as exc:
        return False, f"Não foi possível registrar o reinvestimento: {exc}"


def delete_reinvestment(usuario_id: int, reinvestimento_id: int) -> tuple[bool, str]:
    try:
        with get_session() as db:
            item = db.scalar(select(ReinvestimentoProvento).where(
                ReinvestimentoProvento.id == reinvestimento_id,
                ReinvestimentoProvento.usuario_id == usuario_id,
            ))
            if not item:
                return False, "Reinvestimento não encontrado."
            db.delete(item)
            db.flush()
            rebuild_cash_ledger(db, usuario_id)
            db.commit()
        return True, "Reinvestimento excluído com sucesso."
    except Exception as exc:
        return False, f"Não foi possível excluir o reinvestimento: {exc}"


def proventos_summary(usuario_id: int, usd_brl: Decimal | None = None,
                      as_of: date | None = None) -> dict:
    as_of = as_of or date.today()
    with get_session() as db:
        paid = (
            Provento.usuario_id == usuario_id,
            Provento.status == "PAGO",
            Provento.data_pagamento.is_not(None),
            Provento.data_pagamento <= as_of,
        )
        bruto = db.scalar(select(func.coalesce(func.sum(Provento.valor_bruto_brl), 0)).where(*paid)) or 0
        imposto = db.scalar(select(func.coalesce(func.sum(Provento.imposto_brl), 0)).where(
            *paid, Provento.imposto_confirmado.is_(True)
        )) or 0
        liquido = db.scalar(select(func.coalesce(func.sum(Provento.valor_liquido_brl), 0)).where(
            *paid, Provento.imposto_confirmado.is_(True)
        )) or 0
        reinvestido = db.scalar(select(func.coalesce(func.sum(ReinvestimentoProvento.valor_reinvestido), 0)).where(ReinvestimentoProvento.usuario_id == usuario_id)) or 0
        sem_imposto_confirmado = db.scalar(select(func.count(Provento.id)).where(
            *paid, Provento.imposto_confirmado.is_(False)
        )) or 0
        sem_cambio = db.scalar(select(func.count(Provento.id)).where(
            *paid, Provento.moeda == "USD", Provento.cambio_brl.is_(None)
        )) or 0
        eligible = db.scalars(select(Provento).where(
            Provento.usuario_id == usuario_id,
            Provento.data_com.is_not(None),
            Provento.data_com < as_of,
        )).all()
        receivables = proventos_receivable_value(eligible, as_of, usd_brl)
        if receivables["valor_usd"] and usd_brl is None:
            try:
                from services.quote_service import get_currency_usd_brl
                usd_brl = get_currency_usd_brl()
                receivables = proventos_receivable_value(eligible, as_of, usd_brl)
            except Exception:
                pass
        return {
            "bruto": _d(bruto),
            "imposto": _d(imposto),
            "liquido": _d(liquido),
            "reinvestido": _d(reinvestido),
            "disponivel": _d(liquido) - _d(reinvestido),
            "sem_imposto_confirmado": int(sem_imposto_confirmado),
            "sem_cambio": int(sem_cambio),
            "a_receber_brl": _d(receivables["valor_brl"]),
            "a_receber_usd": _d(receivables["valor_usd"]),
            "a_receber_quantidade": int(receivables["quantidade"]),
            "a_receber_sem_imposto": int(receivables["sem_imposto_confirmado"]),
            "a_receber_sem_cambio": int(receivables["sem_cambio"]),
            "a_receber_completo": bool(receivables["completo"]),
            "cambio_usd_brl": usd_brl,
        }


def list_sync_audits(usuario_id: int, limit: int = 200) -> list[ProventoSyncAudit]:
    with get_session() as db:
        return list(db.scalars(
            select(ProventoSyncAudit)
            .where(ProventoSyncAudit.usuario_id == usuario_id)
            .order_by(desc(ProventoSyncAudit.id))
            .limit(limit)
        ).all())
