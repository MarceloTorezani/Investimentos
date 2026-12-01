from datetime import datetime

from sqlalchemy import DateTime, Integer, String, Text, func
from sqlalchemy.dialects.mysql import BIGINT
from sqlalchemy.orm import Mapped, mapped_column

from config.database import Base


class ProventoSyncLog(Base):
    __tablename__ = "proventos_sync_log"

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    iniciado_em: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())
    finalizado_em: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    ativos_consultados: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    eventos_consultados: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    proventos_criados: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    proventos_atualizados: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    manuais_conciliados: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    legados_conciliados: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    eventos_ignorados: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    erros: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    mensagem: Mapped[str | None] = mapped_column(Text, nullable=True)


class ProventoSyncAudit(Base):
    __tablename__ = "proventos_sync_audit"

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    sync_log_id: Mapped[int] = mapped_column(BIGINT(unsigned=True), nullable=False, index=True)
    usuario_id: Mapped[int] = mapped_column(BIGINT(unsigned=True), nullable=False, index=True)
    ativo_id: Mapped[int] = mapped_column(BIGINT(unsigned=True), nullable=False, index=True)
    provento_id: Mapped[int | None] = mapped_column(BIGINT(unsigned=True), nullable=True, index=True)
    origem: Mapped[str] = mapped_column(String(20), nullable=False)
    acao: Mapped[str] = mapped_column(String(30), nullable=False, index=True)
    chave_externa: Mapped[str | None] = mapped_column(String(64), nullable=True)
    detalhes: Mapped[str | None] = mapped_column(Text, nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())
