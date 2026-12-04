"""Refresh indexed values daily and rebuild monthly snapshots at each month-end."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

from sqlalchemy import select

# Register all SQLAlchemy models before accessing the database metadata.
from database import cash_models, fixed_income_models, investment_models, models, proventos_models, snapshot_audit_models, snapshot_models, sync_models  # noqa: F401
from config.database import get_session
from database.models import Usuario
from services.monthly_snapshot_rebuild_service import rebuild_monthly_snapshots
from services.snapshot_service import refresh_indexed_fixed_income_snapshots


def main() -> None:
    today = datetime.now(ZoneInfo("America/Sao_Paulo")).date()
    with get_session() as db:
        user_ids = list(db.scalars(select(Usuario.id).where(Usuario.ativo.is_(True))).all())

    refreshed_count = 0
    for usuario_id in user_ids:
        result = refresh_indexed_fixed_income_snapshots(int(usuario_id))
        refreshed_count += int(result.get("atualizados", 0))
        if result.get("erro"):
            print(f"Usuário {usuario_id}: snapshots de renda fixa não atualizados: {result['erro']}")
    print(f"Atualização diária de renda fixa: {refreshed_count} item(ns) de snapshot atualizado(s).")

    if (today + timedelta(days=1)).month == today.month:
        print(f"{today:%d/%m/%Y} não é o último dia do mês; nenhum novo snapshot foi salvo.")
        return

    rebuilt_count = 0
    for usuario_id in user_ids:
        try:
            result = rebuild_monthly_snapshots(int(usuario_id), today=today)
        except Exception as exc:
            print(f"Usuário {usuario_id}: falha ao reconstruir histórico mensal: {exc}")
            continue
        rebuilt_count += int(result.get("criados", 0)) + int(result.get("atualizados", 0))
        if result.get("erros") or result.get("ignorados"):
            print(f"Usuário {usuario_id}: {result}")
        else:
            print(
                f"Usuário {usuario_id}: {result.get('criados', 0)} criado(s), "
                f"{result.get('atualizados', 0)} atualizado(s), "
                f"{result.get('meses_processados', 0)} mês(es) reconstruído(s)."
            )

    print(f"Fechamento mensal de {today:%d/%m/%Y}: {rebuilt_count} snapshot(s) criado(s) ou atualizado(s).")


if __name__ == "__main__":
    main()
