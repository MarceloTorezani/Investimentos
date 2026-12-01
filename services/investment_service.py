from datetime import date
from decimal import Decimal, InvalidOperation

from sqlalchemy import desc, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import joinedload

from config.database import get_session
from database.investment_models import Ativo, Operacao, AuditoriaOperacao
from database.corporate_action_models import CorporateAction
from database.proventos_models import ReinvestimentoProvento
from services.cash_service import rebuild_cash_ledger, sync_operation_movement
from services.corporate_action_math import quantity_after_history

ASSET_TYPES = {
    "Ação Nacional": ("ACAO", "B3", "BRL"),
    "Fundo Imobiliário (FII)": ("FII", "B3", "BRL"),
    "Stock Americana": ("STOCK", "USA", "USD"),
    "ETF Internacional": ("ETF", "USA", "USD"),
    "BDR": ("BDR", "B3", "BRL"),
}

def _operation_snapshot(op: Operacao) -> dict:
    return {
        "id": int(op.id) if op.id is not None else None,
        "usuario_id": int(op.usuario_id),
        "ativo_id": int(op.ativo_id),
        "tipo": op.tipo,
        "data_operacao": op.data_operacao.isoformat(),
        "quantidade": str(op.quantidade),
        "preco_unitario": str(op.preco_unitario),
        "taxas": str(op.taxas),
        "moeda": op.moeda,
        "cambio_brl": str(op.cambio_brl),
        "valor_bruto": str(op.valor_bruto),
        "valor_total": str(op.valor_total),
        "observacao": op.observacao,
        "ativo_codigo": op.ativo.codigo if op.ativo else None,
        "ativo_nome": op.ativo.nome if op.ativo else None,
        "ativo_tipo": op.ativo.tipo if op.ativo else None,
        "ativo_mercado": op.ativo.mercado if op.ativo else None,
    }



def _positive_decimal(value, field: str) -> Decimal:
    try:
        number = Decimal(str(value))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError(f"{field} inválido.")
    if number <= 0:
        raise ValueError(f"{field} deve ser maior que zero.")
    return number


def _validate_operation_values(
    *,
    tipo_label: str,
    tipo_operacao: str,
    data_operacao: date,
    quantidade,
    preco_unitario,
    taxas,
    cambio_brl,
) -> tuple[Decimal, Decimal, Decimal, Decimal]:
    if tipo_label not in ASSET_TYPES:
        raise ValueError("Tipo de investimento inválido.")
    if tipo_operacao not in {"COMPRA", "VENDA"}:
        raise ValueError("Tipo de operação inválido.")
    if data_operacao > date.today():
        raise ValueError("A data da operação não pode ser futura.")

    q = _positive_decimal(quantidade, "Quantidade")
    p = _positive_decimal(preco_unitario, "Preço unitário")
    try:
        t = Decimal("0") if taxas in (None, "") else Decimal(str(taxas))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("Taxas inválidas.")
    if t < 0:
        raise ValueError("Taxas não podem ser negativas.")

    c = Decimal("1") if cambio_brl in (None, "") else _positive_decimal(cambio_brl, "Câmbio")
    if tipo_label in {"Stock Americana", "ETF Internacional"} and c <= 0:
        raise ValueError("Informe o câmbio USD/BRL para ativos internacionais.")
    return q, p, t, c


def get_or_create_ativo(codigo: str, tipo_label: str, nome: str | None = None) -> Ativo:
    codigo = codigo.strip().upper()
    if not codigo:
        raise ValueError("Informe a sigla do ativo.")
    tipo, mercado, moeda = ASSET_TYPES[tipo_label]

    with get_session() as db:
        ativo = db.scalar(select(Ativo).where(Ativo.codigo == codigo, Ativo.mercado == mercado))
        if ativo:
            if ativo.tipo != tipo:
                raise ValueError("O ativo já existe com outro tipo de investimento.")
            if nome and nome.strip() and ativo.nome != nome.strip():
                ativo.nome = nome.strip()
                db.commit()
            return ativo
        ativo = Ativo(codigo=codigo, nome=nome.strip() if nome else None, tipo=tipo, mercado=mercado, moeda=moeda)
        db.add(ativo)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            ativo = db.scalar(select(Ativo).where(Ativo.codigo == codigo, Ativo.mercado == mercado))
            if not ativo:
                raise
        return ativo


def current_quantity(usuario_id: int, ativo_id: int, exclude_operation_id: int | None = None) -> Decimal:
    with get_session() as db:
        operations = db.scalars(select(Operacao).where(
            Operacao.usuario_id == usuario_id, Operacao.ativo_id == ativo_id,
        ).order_by(Operacao.data_operacao, Operacao.id)).all()
        actions = db.scalars(select(CorporateAction).where(
            CorporateAction.ativo_id == ativo_id,
        ).order_by(CorporateAction.data_evento, CorporateAction.id)).all()
        return quantity_after_history(operations, actions, date.today(), exclude_operation_id=exclude_operation_id)


def _build_operation(
    *,
    usuario_id: int,
    ativo_id: int,
    tipo_operacao: str,
    data_operacao: date,
    q: Decimal,
    p: Decimal,
    t: Decimal,
    moeda: str,
    c: Decimal,
    observacao: str | None,
) -> Operacao:
    valor_bruto = q * p
    valor_total = valor_bruto + t if tipo_operacao == "COMPRA" else valor_bruto - t
    if valor_total < 0:
        raise ValueError("O valor líquido da venda não pode ser negativo.")
    return Operacao(
        usuario_id=usuario_id,
        ativo_id=ativo_id,
        tipo=tipo_operacao,
        data_operacao=data_operacao,
        quantidade=q,
        preco_unitario=p,
        taxas=t,
        moeda=moeda,
        cambio_brl=c,
        valor_bruto=valor_bruto,
        valor_total=valor_total,
        observacao=observacao.strip() if observacao else None,
    )


def create_operation(
    usuario_id: int,
    tipo_label: str,
    codigo: str,
    nome: str | None,
    tipo_operacao: str,
    data_operacao: date,
    quantidade,
    preco_unitario,
    taxas,
    cambio_brl,
    observacao: str | None,
) -> tuple[bool, str]:
    try:
        q, p, t, c = _validate_operation_values(
            tipo_label=tipo_label,
            tipo_operacao=tipo_operacao,
            data_operacao=data_operacao,
            quantidade=quantidade,
            preco_unitario=preco_unitario,
            taxas=taxas,
            cambio_brl=cambio_brl,
        )
        ativo = get_or_create_ativo(codigo, tipo_label, nome)
        if tipo_operacao == "VENDA":
            posicao = current_quantity(usuario_id, ativo.id)
            if q > posicao:
                return False, f"Quantidade insuficiente para venda. Posição disponível: {posicao}."

        with get_session() as db:
            operacao = _build_operation(
                usuario_id=usuario_id,
                ativo_id=ativo.id,
                tipo_operacao=tipo_operacao,
                data_operacao=data_operacao,
                q=q,
                p=p,
                t=t,
                moeda=ASSET_TYPES[tipo_label][2],
                c=c,
                observacao=observacao,
            )
            db.add(operacao)
            db.flush()
            sync_operation_movement(db, operacao)
            operacao.ativo = db.get(Ativo, ativo.id)
            db.add(AuditoriaOperacao(
                usuario_id=usuario_id,
                operacao_id=operacao.id,
                acao="CRIACAO",
                dados_depois=_operation_snapshot(operacao),
            ))
            db.commit()
        return True, f"{tipo_operacao.title()} {ativo.codigo} registrada com sucesso."
    except Exception as exc:
        return False, f"Não foi possível salvar a operação: {exc}"


def get_operation(usuario_id: int, operation_id: int) -> Operacao | None:
    with get_session() as db:
        return db.scalar(
            select(Operacao)
            .options(joinedload(Operacao.ativo))
            .where(Operacao.id == operation_id, Operacao.usuario_id == usuario_id)
        )


def update_operation(
    usuario_id: int,
    operation_id: int,
    tipo_label: str,
    codigo: str,
    nome: str | None,
    tipo_operacao: str,
    data_operacao: date,
    quantidade,
    preco_unitario,
    taxas,
    cambio_brl,
    observacao: str | None,
) -> tuple[bool, str]:
    try:
        q, p, t, c = _validate_operation_values(
            tipo_label=tipo_label,
            tipo_operacao=tipo_operacao,
            data_operacao=data_operacao,
            quantidade=quantidade,
            preco_unitario=preco_unitario,
            taxas=taxas,
            cambio_brl=cambio_brl,
        )
        with get_session() as db:
            operacao = db.scalar(
                select(Operacao).where(
                    Operacao.id == operation_id,
                    Operacao.usuario_id == usuario_id,
                )
            )
            if not operacao:
                return False, "Operação não encontrada ou não pertence ao usuário logado."

            db.refresh(operacao)
            antes = _operation_snapshot(operacao)

            ativo = db.scalar(
                select(Ativo).where(
                    Ativo.codigo == codigo.strip().upper(),
                    Ativo.mercado == ASSET_TYPES[tipo_label][1],
                )
            )
            if ativo is None:
                ativo = Ativo(
                    codigo=codigo.strip().upper(),
                    nome=nome.strip() if nome else None,
                    tipo=ASSET_TYPES[tipo_label][0],
                    mercado=ASSET_TYPES[tipo_label][1],
                    moeda=ASSET_TYPES[tipo_label][2],
                )
                db.add(ativo)
                db.flush()
            elif ativo.tipo != ASSET_TYPES[tipo_label][0]:
                return False, "O ativo já existe com outro tipo de investimento."
            elif nome and nome.strip():
                ativo.nome = nome.strip()

            # A venda deve ser validada contra a posição sem a própria operação editada.
            if tipo_operacao == "VENDA":
                history = db.scalars(select(Operacao).where(
                    Operacao.usuario_id == usuario_id, Operacao.ativo_id == ativo.id,
                ).order_by(Operacao.data_operacao, Operacao.id)).all()
                actions = db.scalars(select(CorporateAction).where(
                    CorporateAction.ativo_id == ativo.id,
                ).order_by(CorporateAction.data_evento, CorporateAction.id)).all()
                posicao = quantity_after_history(history, actions, date.today(), exclude_operation_id=operation_id)
                if q > posicao:
                    return False, f"Quantidade insuficiente para venda. Posição disponível: {posicao}."

            valor_bruto = q * p
            valor_total = valor_bruto + t if tipo_operacao == "COMPRA" else valor_bruto - t
            if valor_total < 0:
                return False, "O valor líquido da venda não pode ser negativo."

            operacao.ativo_id = ativo.id
            operacao.tipo = tipo_operacao
            operacao.data_operacao = data_operacao
            operacao.quantidade = q
            operacao.preco_unitario = p
            operacao.taxas = t
            operacao.moeda = ASSET_TYPES[tipo_label][2]
            operacao.cambio_brl = c
            operacao.valor_bruto = valor_bruto
            operacao.valor_total = valor_total
            operacao.observacao = observacao.strip() if observacao else None
            db.flush()
            sync_operation_movement(db, operacao)
            depois = _operation_snapshot(operacao)
            db.add(AuditoriaOperacao(
                usuario_id=usuario_id,
                operacao_id=operacao.id,
                acao="ALTERACAO",
                dados_antes=antes,
                dados_depois=depois,
            ))
            db.commit()

        return True, "Operação atualizada com sucesso."
    except Exception as exc:
        return False, f"Não foi possível atualizar a operação: {exc}"


def list_operations(usuario_id: int, limit: int = 100) -> list[Operacao]:
    with get_session() as db:
        return list(
            db.scalars(
                select(Operacao)
                .options(joinedload(Operacao.ativo))
                .where(Operacao.usuario_id == usuario_id)
                .order_by(desc(Operacao.data_operacao), desc(Operacao.id))
                .limit(limit)
            ).all()
        )


def list_audit_history(usuario_id: int, limit: int = 200) -> list[AuditoriaOperacao]:
    with get_session() as db:
        return list(db.scalars(
            select(AuditoriaOperacao)
            .where(AuditoriaOperacao.usuario_id == usuario_id)
            .order_by(AuditoriaOperacao.criado_em.desc(), AuditoriaOperacao.id.desc())
            .limit(limit)
        ).all())


def get_portfolio_summary(usuario_id: int) -> list[dict]:
    with get_session() as db:
        rows = db.execute(
            select(
                Ativo.codigo,
                Ativo.nome,
                Ativo.tipo,
                Ativo.moeda,
                func.sum(func.if_(Operacao.tipo == "COMPRA", Operacao.quantidade, -Operacao.quantidade)).label("quantidade"),
                func.sum(func.if_(Operacao.tipo == "COMPRA", Operacao.valor_total, -Operacao.valor_total)).label("custo_liquido"),
            )
            .join(Operacao, Operacao.ativo_id == Ativo.id)
            .where(Operacao.usuario_id == usuario_id)
            .group_by(Ativo.codigo, Ativo.nome, Ativo.tipo, Ativo.moeda)
        ).all()
        return [dict(row._mapping) for row in rows if Decimal(str(row.quantidade or 0)) > 0]


def delete_operation(usuario_id: int, operation_id: int) -> tuple[bool, str]:
    try:
        with get_session() as db:
            operacao = db.scalar(
                select(Operacao)
                .options(joinedload(Operacao.ativo))
                .where(Operacao.id == operation_id, Operacao.usuario_id == usuario_id)
            )
            if not operacao:
                return False, "Operação não encontrada ou não pertence ao usuário logado."

            antes = _operation_snapshot(operacao)
            linked_reinvestments = list(db.scalars(select(ReinvestimentoProvento).where(
                ReinvestimentoProvento.usuario_id == usuario_id,
                ReinvestimentoProvento.operacao_id == operation_id,
            )).all())
            db.add(AuditoriaOperacao(
                usuario_id=usuario_id,
                operacao_id=operacao.id,
                acao="EXCLUSAO",
                dados_antes=antes,
            ))
            db.delete(operacao)
            db.flush()
            for reinvestment in linked_reinvestments:
                reinvestment.operacao_id = None
            rebuild_cash_ledger(db, usuario_id)
            db.commit()
        return True, "Operação excluída com sucesso. A exclusão foi registrada na auditoria."
    except Exception as exc:
        return False, f"Não foi possível excluir a operação: {exc}"


def list_operation_audit(usuario_id: int, operation_id: int) -> list[AuditoriaOperacao]:
    with get_session() as db:
        return list(db.scalars(
            select(AuditoriaOperacao)
            .where(
                AuditoriaOperacao.usuario_id == usuario_id,
                AuditoriaOperacao.operacao_id == operation_id,
            )
            .order_by(AuditoriaOperacao.criado_em.desc(), AuditoriaOperacao.id.desc())
        ).all())
