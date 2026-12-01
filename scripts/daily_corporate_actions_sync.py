#!/usr/bin/env python3
"""Sincroniza diariamente eventos corporativos globais de ações e ETFs."""

import logging
import sys
from pathlib import Path

APP_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(APP_DIR))

from config.database import init_db  # noqa: E402
from services.corporate_action_service import sync_global_corporate_actions  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")


if __name__ == "__main__":
    init_db()
    result = sync_global_corporate_actions()
    print(
        "Sincronização de eventos corporativos concluída: "
        f"ativos={result['ativos']}; eventos={result['eventos']}; "
        f"criados={result['criados']}; atualizados={result['atualizados']}; "
        f"ignorados={result['ignorados']}; erros={result['erros']}; "
        f"snapshots_recalculados={result['snapshots_recalculados']}"
    )
