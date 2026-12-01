"""Recalculate stored provento taxes using the configured policy."""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

# Register every model before a write/commit so SQLAlchemy can resolve all
# string-based foreign-key targets without running create_all on the database.
from database import investment_models, models, proventos_models, snapshot_models, sync_models  # noqa: F401
from sqlalchemy import select
from sqlalchemy.orm import joinedload

from config.database import get_session
from database.proventos_models import Provento
from services.provento_service import _historical_fx
from services.provento_tax import calculate_tax, prescribed_tax_rate, resolve_provento_dates


def main() -> int:
    parser = argparse.ArgumentParser(description="Recalcula os impostos dos proventos conforme as regras configuradas.")
    parser.add_argument("--apply", action="store_true", help="Grava as alterações. Sem esta opção, apenas simula.")
    args = parser.parse_args()

    updated = 0
    unresolved = 0
    with get_session() as db:
        items = db.scalars(select(Provento).options(joinedload(Provento.ativo))).all()
        for item in items:
            data_com, data_ex = resolve_provento_dates(item.data_com, item.data_ex, item.ativo.mercado)
            rate = prescribed_tax_rate(item.ativo.tipo, item.tipo, data_com)
            if rate is None:
                unresolved += 1
                continue

            gross = item.valor_bruto
            tax = calculate_tax(gross, rate)
            currency = item.ativo.moeda or item.moeda
            fx = None
            if currency == "BRL":
                fx = 1
            else:
                fx = _historical_fx(item.data_pagamento) or item.cambio_brl

            if args.apply:
                item.data_com = data_com
                item.data_ex = data_ex
                item.moeda = currency
                item.cambio_brl = fx
                item.imposto = tax
                item.valor_liquido = gross - tax
                item.imposto_confirmado = True
                item.valor_bruto_brl = gross * fx if fx else None
                item.imposto_brl = tax * fx if fx else None
                item.valor_liquido_brl = (gross - tax) * fx if fx else None
            updated += 1
        if args.apply:
            db.commit()

    mode = "Gravados" if args.apply else "Simulação: seriam atualizados"
    print(f"{mode}: {updated}; sem regra/datas suficientes: {unresolved}.")
    if not args.apply:
        print("Execute novamente com --apply para gravar as alterações.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
