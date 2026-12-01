"""Save one automatic portfolio snapshot per user on the last calendar day of each month."""

from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select

# Register all SQLAlchemy models before accessing the database metadata.
from database import cash_models, investment_models, models, proventos_models, snapshot_models, sync_models  # noqa: F401
from config.database import get_session
from database.models import Usuario
from services.portfolio_service import calculate_portfolio
from services.snapshot_service import save_daily_snapshot


def main() -> None:
    today = datetime.now(ZoneInfo("America/Sao_Paulo")).date()
    if (today + timedelta(days=1)).month == today.month:
        print(f"{today:%d/%m/%Y} não é o último dia do mês; nenhum snapshot foi salvo.")
        return

    with get_session() as db:
        user_ids = list(db.scalars(select(Usuario.id).where(Usuario.ativo.is_(True))).all())

    saved_count = 0
    for usuario_id in user_ids:
        portfolio = calculate_portfolio(int(usuario_id))
        if not portfolio["posicoes"] and not portfolio["saldo_caixa_brl"] and not portfolio["saldo_caixa_usd"]:
            continue
        saved, message = save_daily_snapshot(
            int(usuario_id), portfolio, force=True, snapshot_date=today
        )
        print(f"Usuário {usuario_id}: {message}")
        saved_count += int(saved)

    print(f"Fechamento mensal de {today:%d/%m/%Y}: {saved_count} snapshot(s) salvo(s).")


if __name__ == "__main__":
    main()
