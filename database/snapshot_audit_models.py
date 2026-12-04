from datetime import datetime

from sqlalchemy import DateTime, ForeignKey, Integer, String, Text, func
from sqlalchemy.dialects.mysql import BIGINT
from sqlalchemy.orm import Mapped, mapped_column

from config.database import Base


class SnapshotRebuildAudit(Base):
    __tablename__ = "snapshot_rebuild_audits"

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    usuario_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("usuarios.id", ondelete="CASCADE"), nullable=False, index=True
    )
    iniciado_em: Mapped[datetime] = mapped_column(DateTime, nullable=False, index=True)
    concluido_em: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())
    status: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    meses_processados: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    criados: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    atualizados: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    removidos: Mapped[int] = mapped_column(Integer, nullable=False, default=0, server_default="0")
    ignorados_json: Mapped[str | None] = mapped_column(Text, nullable=True)
    erros_json: Mapped[str | None] = mapped_column(Text, nullable=True)
