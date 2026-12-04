"""Idempotently builds the initial cash ledger from existing operations and dividends."""

from sqlalchemy import select

# Import all models before opening the session so SQLAlchemy resolves every FK.
from database import models  # noqa: F401
from database import investment_models  # noqa: F401
from database import snapshot_models  # noqa: F401
from database import proventos_models  # noqa: F401
from database import sync_models  # noqa: F401
from database import cash_models  # noqa: F401
from database import snapshot_audit_models  # noqa: F401
from config.database import get_session
from database.investment_models import Operacao
from database.proventos_models import Provento, ReinvestimentoProvento
from database.fixed_income_models import RendaFixaMovimentacao
from services.cash_service import rebuild_cash_ledger


def main() -> None:
    with get_session() as db:
        user_ids = set(db.scalars(select(Operacao.usuario_id).distinct()).all())
        user_ids.update(db.scalars(select(Provento.usuario_id).distinct()).all())
        user_ids.update(db.scalars(select(ReinvestimentoProvento.usuario_id).distinct()).all())
        user_ids.update(db.scalars(select(RendaFixaMovimentacao.usuario_id).distinct()).all())
        for usuario_id in sorted(user_ids):
            rebuild_cash_ledger(db, int(usuario_id))

        db.commit()

    print(f"Livro-caixa reconstruído para {len(user_ids)} usuário(s).")


if __name__ == "__main__":
    main()
