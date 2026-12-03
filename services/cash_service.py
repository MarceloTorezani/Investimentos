from decimal import Decimal

from sqlalchemy import delete, func, select

from config.database import get_session
from database.cash_models import CashMovement
from database.investment_models import Operacao
from database.proventos_models import Provento, ReinvestimentoProvento
from database.fixed_income_models import RendaFixaMovimentacao

ZERO = Decimal("0")
SYSTEM_ORIGINS = (
    "OPERACAO", "PROVENTO", "APORTE_COMPRA", "RETIRADA_VENDA",
    "RETIRADA_PROVENTO", "RENDA_FIXA", "APORTE_RF", "RETIRADA_RF",
    "APORTE_IMPOSTO",
)
REBUILD_ORIGINS = (*SYSTEM_ORIGINS, "REINVESTIMENTO")


def _d(value) -> Decimal:
    return Decimal(str(value)) if value is not None else ZERO


def rebuild_cash_ledger(db, usuario_id: int) -> dict[str, int]:
    """Build paired contribution/withdrawal entries; modeled cash closes at zero."""
    db.flush()
    db.execute(delete(CashMovement).where(
        CashMovement.usuario_id == usuario_id,
        CashMovement.origem_tipo.in_(REBUILD_ORIGINS),
    ))
    db.flush()

    operations = db.scalars(select(Operacao).where(
        Operacao.usuario_id == usuario_id,
    ).order_by(Operacao.data_operacao, Operacao.id)).all()
    proventos = db.scalars(select(Provento).where(
        Provento.usuario_id == usuario_id,
        Provento.status == "PAGO",
        Provento.data_pagamento.is_not(None),
        Provento.imposto_confirmado.is_(True),
    )).all()
    renda_fixa = db.scalars(select(RendaFixaMovimentacao).where(
        RendaFixaMovimentacao.usuario_id == usuario_id,
    )).all()
    events = []
    # This is a return-flow ledger, not an available-cash account. Each
    # investment is paired with its own contribution or withdrawal, so entries
    # never roll forward to fund later purchases.
    events.extend((
        op.data_operacao, 0 if op.tipo == "VENDA" else 3, int(op.id), "OPERACAO", op
    ) for op in operations)
    events.extend((p.data_pagamento, 1, int(p.id), "PROVENTO", p) for p in proventos)
    rf_priority = {"RESGATE": 0, "JUROS": 0, "AMORTIZACAO": 0, "IMPOSTO": 1, "APLICACAO": 3}
    events.extend((m.data_movimentacao, rf_priority.get(m.tipo, 3), int(m.id), "RENDA_FIXA", m) for m in renda_fixa)
    events.sort(key=lambda event: (event[0], event[1], event[2]))

    counts = {origin: 0 for origin in SYSTEM_ORIGINS}

    def add_movement(*, day, tipo, moeda, valor, cambio, origem, origem_id, external, description):
        fx = Decimal("1") if moeda == "BRL" else cambio
        value_brl = valor * fx if fx is not None else None
        db.add(CashMovement(
            usuario_id=usuario_id, data_movimentacao=day, tipo=tipo, moeda=moeda,
            valor=valor, cambio_brl=fx, valor_brl=value_brl,
            origem_tipo=origem, origem_id=origem_id, fluxo_externo=external,
            descricao=description,
        ))
        if origem in counts:
            counts[origem] += 1

    for day, _, item_id, event_type, item in events:
        if event_type == "OPERACAO":
            currency = item.moeda
            amount = _d(item.valor_total)
            fx = _d(item.cambio_brl) if item.cambio_brl is not None else None
            if item.tipo == "COMPRA":
                add_movement(
                    day=day, tipo="APORTE", moeda=currency, valor=amount,
                    cambio=fx, origem="APORTE_COMPRA", origem_id=item_id, external=True,
                    description=f"Aporte integral para compra #{item_id}",
                )
                amount = -amount
                add_movement(
                    day=day, tipo=item.tipo, moeda=currency, valor=amount, cambio=fx,
                    origem="OPERACAO", origem_id=item_id, external=False,
                    description=f"Compra do ativo #{item.ativo_id}",
                )
            else:
                add_movement(
                    day=day, tipo=item.tipo, moeda=currency, valor=amount, cambio=fx,
                    origem="OPERACAO", origem_id=item_id, external=False,
                    description=f"Venda do ativo #{item.ativo_id}",
                )
                add_movement(
                    day=day, tipo="RETIRADA", moeda=currency, valor=-amount,
                    cambio=fx, origem="RETIRADA_VENDA", origem_id=item_id, external=True,
                    description=f"Retirada integral da venda #{item_id}",
                )
        elif event_type == "PROVENTO":
            amount = _d(item.valor_liquido)
            if amount <= ZERO:
                continue
            currency = item.moeda or "BRL"
            fx = Decimal("1") if currency == "BRL" else (_d(item.cambio_brl) if item.cambio_brl is not None else None)
            add_movement(
                day=day, tipo="PROVENTO", moeda=currency, valor=amount, cambio=fx,
                origem="PROVENTO", origem_id=item_id, external=False,
                description=f"Provento líquido #{item_id}",
            )
            add_movement(
                day=day, tipo="RETIRADA", moeda=currency, valor=-amount,
                cambio=fx, origem="RETIRADA_PROVENTO", origem_id=item_id, external=True,
                description=f"Retirada integral do provento #{item_id}",
            )
        elif event_type == "RENDA_FIXA":
            amount = _d(item.valor)
            if item.tipo == "APLICACAO":
                add_movement(
                    day=day, tipo="APORTE", moeda="BRL", valor=amount,
                    cambio=Decimal("1"), origem="APORTE_RF", origem_id=item_id,
                    external=True, description=f"Aporte integral para renda fixa #{item.renda_fixa_id}",
                )
                amount = -amount
                add_movement(
                    day=day, tipo=item.tipo, moeda="BRL", valor=amount, cambio=Decimal("1"),
                    origem="RENDA_FIXA", origem_id=item_id, external=False,
                    description=f"Aplicação em renda fixa #{item.renda_fixa_id}",
                )
            elif item.tipo == "IMPOSTO":
                add_movement(
                    day=day, tipo="APORTE", moeda="BRL", valor=amount,
                    cambio=Decimal("1"), origem="APORTE_IMPOSTO", origem_id=item_id,
                    external=True, description=f"Aporte para pagamento de imposto #{item_id}",
                )
                add_movement(
                    day=day, tipo="IMPOSTO", moeda="BRL", valor=-amount, cambio=Decimal("1"),
                    origem="RENDA_FIXA", origem_id=item_id, external=False,
                    description=f"Imposto em renda fixa #{item.renda_fixa_id}",
                )
            else:
                add_movement(
                    day=day, tipo=item.tipo, moeda="BRL", valor=amount, cambio=Decimal("1"),
                    origem="RENDA_FIXA", origem_id=item_id, external=False,
                    description=f"{item.tipo.title()} em renda fixa #{item.renda_fixa_id}",
                )
                add_movement(
                    day=day, tipo="RETIRADA", moeda="BRL", valor=-amount,
                    cambio=Decimal("1"), origem="RETIRADA_RF", origem_id=item_id,
                    external=True, description=f"Retirada integral em renda fixa #{item.renda_fixa_id}",
                )
    return counts


def rebuild_user_cash_ledger(usuario_id: int) -> dict[str, int]:
    """Rebuild and commit one user's paired flow history."""
    with get_session() as db:
        result = rebuild_cash_ledger(db, usuario_id)
        db.commit()
    return result


def sync_operation_movement(db, operation: Operacao) -> None:
    rebuild_cash_ledger(db, int(operation.usuario_id))


def sync_provento_movement(db, provento: Provento) -> None:
    rebuild_cash_ledger(db, int(provento.usuario_id))


def sync_reinvestment_movement(db, reinvestment: ReinvestimentoProvento) -> None:
    rebuild_cash_ledger(db, int(reinvestment.usuario_id))


def cash_balances(usuario_id: int) -> dict[str, Decimal]:
    with get_session() as db:
        rows = db.execute(
            select(CashMovement.moeda, func.coalesce(func.sum(CashMovement.valor), 0))
            .where(CashMovement.usuario_id == usuario_id, CashMovement.origem_tipo.in_(SYSTEM_ORIGINS))
            .group_by(CashMovement.moeda)
        ).all()
    balances = {"BRL": ZERO, "USD": ZERO}
    for currency, amount in rows:
        balances[currency] = _d(amount)
    return balances


def list_cash_movements(usuario_id: int, limit: int = 500) -> list[CashMovement]:
    with get_session() as db:
        return list(db.scalars(
            select(CashMovement)
            .where(CashMovement.usuario_id == usuario_id, CashMovement.origem_tipo.in_(SYSTEM_ORIGINS))
            .order_by(CashMovement.data_movimentacao.desc(), CashMovement.id.desc())
            .limit(limit)
        ).all())




