from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation

from sqlalchemy import select

from config.database import get_session
from database.ipca_projection_models import IpcaProjection
from database.models import Usuario


def list_ipca_projections(start: date | None = None, end: date | None = None) -> list[IpcaProjection]:
    stmt = select(IpcaProjection)
    if start is not None:
        stmt = stmt.where(IpcaProjection.competencia >= start.replace(day=1))
    if end is not None:
        stmt = stmt.where(IpcaProjection.competencia <= end.replace(day=1))
    with get_session() as db:
        return list(db.scalars(stmt.order_by(IpcaProjection.competencia)).all())


def _require_admin(db, usuario_id: int) -> None:
    is_admin = db.scalar(select(Usuario.id).where(
        Usuario.id == usuario_id, Usuario.ativo.is_(True), Usuario.eh_admin.is_(True)
    ))
    if not is_admin:
        raise PermissionError("Apenas um administrador pode manter as projeções globais de IPCA.")


def _invalidate_indicator_cache() -> None:
    from services.brapi_fixed_income import clear_fixed_income_api_cache

    clear_fixed_income_api_cache()


def save_ipca_projection(
    usuario_id: int,
    competencia: date,
    percentual,
    observacao: str | None = None,
) -> tuple[bool, str]:
    try:
        month = competencia.replace(day=1)
        try:
            rate = Decimal(str(percentual).replace(",", "."))
        except (InvalidOperation, ValueError, TypeError):
            raise ValueError("Informe uma projeção mensal de IPCA válida.")
        if not rate.is_finite() or rate <= Decimal("-100"):
            raise ValueError("A variação do IPCA deve ser maior que -100%.")
        note = observacao.strip() if observacao and observacao.strip() else None
        with get_session() as db:
            _require_admin(db, usuario_id)
            item = db.scalar(select(IpcaProjection).where(IpcaProjection.competencia == month))
            if item is None:
                item = IpcaProjection(competencia=month, percentual=rate)
                db.add(item)
            item.percentual = rate
            item.observacao = note
            item.atualizado_por = usuario_id
            db.commit()
        _invalidate_indicator_cache()
        return True, f"Projeção de IPCA para {month:%m/%Y} salva para todas as carteiras."
    except Exception as exc:
        return False, str(exc)


def delete_ipca_projection(usuario_id: int, projection_id: int) -> tuple[bool, str]:
    try:
        with get_session() as db:
            _require_admin(db, usuario_id)
            item = db.get(IpcaProjection, projection_id)
            if item is None:
                return False, "Projeção de IPCA não encontrada."
            month = item.competencia
            db.delete(item)
            db.commit()
        _invalidate_indicator_cache()
        return True, f"Projeção de IPCA para {month:%m/%Y} removida."
    except Exception as exc:
        return False, str(exc)
