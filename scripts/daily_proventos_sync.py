#!/usr/bin/env python3
"""Rotina diária ou recuperação histórica dos proventos."""

import argparse
import logging
import os
import sys
from datetime import date
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

from config.database import init_db  # noqa: E402
from services.provento_sync_service import sync_proventos  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")


def parse_args():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--historico", action="store_true", help="Busca desde a primeira compra de cada ativo")
    parser.add_argument("--dry-run", action="store_true", help="Simula sem gravar proventos")
    parser.add_argument("--usuario-id", type=int, help="Limita a execução a um usuário")
    parser.add_argument("--start-date", type=date.fromisoformat, help="Data inicial YYYY-MM-DD")
    parser.add_argument("--end-date", type=date.fromisoformat, help="Data final YYYY-MM-DD")
    return parser.parse_args()


if __name__ == "__main__":
    args = parse_args()
    init_db()
    stats = sync_proventos(
        historico=args.historico,
        days_back=int(os.getenv("PROVENTO_SYNC_DAYS_BACK", "731")),
        days_forward=int(os.getenv("PROVENTO_SYNC_DAYS_FORWARD", "731")),
        usuario_id=args.usuario_id,
        start_date=args.start_date,
        end_date=args.end_date,
        dry_run=args.dry_run,
    )
    print(
        "Sincronizacao concluida: "
        f"ativos={stats.ativos_consultados}; eventos={stats.eventos_consultados}; "
        f"criados={stats.proventos_criados}; atualizados={stats.proventos_atualizados}; "
        f"manuais_conciliados={stats.manuais_conciliados}; legados_conciliados={stats.legados_conciliados}; "
        f"ignorados={stats.eventos_ignorados}; erros={stats.erros}"
    )
