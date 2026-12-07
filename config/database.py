import os
from functools import lru_cache

from dotenv import load_dotenv
from sqlalchemy import create_engine, text
from sqlalchemy.engine import URL
from sqlalchemy.orm import DeclarativeBase, sessionmaker

load_dotenv()


class Base(DeclarativeBase):
    pass


def _required_env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"Variável de ambiente {name} não configurada.")
    return value


@lru_cache(maxsize=1)
def get_engine():
    database_url = os.getenv("DATABASE_URL")
    if database_url:
        # Permite URL do tipo mysql+pymysql://usuario:senha@host:3306/banco
        return create_engine(
            database_url,
            pool_pre_ping=True,
            pool_recycle=280,
            pool_size=int(os.getenv("DB_POOL_SIZE", "5")),
            max_overflow=int(os.getenv("DB_MAX_OVERFLOW", "5")),
            connect_args={"connect_timeout": int(os.getenv("DB_CONNECT_TIMEOUT", "10"))},
        )

    url = URL.create(
        drivername="mysql+pymysql",
        username=_required_env("DB_USER"),
        password=_required_env("DB_PASSWORD"),
        host=os.getenv("DB_HOST", "localhost"),
        port=int(os.getenv("DB_PORT", "3306")),
        database=_required_env("DB_NAME"),
        query={"charset": "utf8mb4"},
    )

    return create_engine(
        url,
        pool_pre_ping=True,
        pool_recycle=280,
        pool_size=int(os.getenv("DB_POOL_SIZE", "5")),
        max_overflow=int(os.getenv("DB_MAX_OVERFLOW", "5")),
        connect_args={"connect_timeout": int(os.getenv("DB_CONNECT_TIMEOUT", "10"))},
    )


SessionLocal = sessionmaker(
    autocommit=False,
    autoflush=False,
    expire_on_commit=False,
)


def get_session():
    return SessionLocal(bind=get_engine())


def test_connection() -> None:
    with get_engine().connect() as connection:
        connection.execute(text("SELECT 1"))


def init_db() -> None:
    # Importa os modelos antes do create_all para registrar as tabelas.
    from database import models  # noqa: F401
    from database import investment_models  # noqa: F401
    from database import snapshot_models  # noqa: F401
    from database import proventos_models  # noqa: F401
    from database import sync_models  # noqa: F401
    from database import cash_models  # noqa: F401
    from database import fixed_income_models  # noqa: F401
    from database import ipca_projection_models  # noqa: F401
    from database import corporate_action_models  # noqa: F401
    from database import snapshot_audit_models  # noqa: F401

    Base.metadata.create_all(bind=get_engine())
