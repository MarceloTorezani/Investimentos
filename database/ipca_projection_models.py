from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Date, DateTime, ForeignKey, Numeric, String, UniqueConstraint, func
from sqlalchemy.dialects.mysql import BIGINT
from sqlalchemy.orm import Mapped, mapped_column

from config.database import Base


class IpcaProjection(Base):
    """Global monthly IPCA forecasts entered and maintained by administrators."""

    __tablename__ = "renda_fixa_ipca_projecoes_global"

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    competencia: Mapped[date] = mapped_column(Date, nullable=False)
    percentual: Mapped[Decimal] = mapped_column(Numeric(12, 6), nullable=False)
    observacao: Mapped[str | None] = mapped_column(String(255), nullable=True)
    atualizado_por: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("usuarios.id", ondelete="SET NULL"), nullable=True, index=True
    )
    criado_em: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())
    atualizado_em: Mapped[datetime] = mapped_column(
        DateTime, nullable=False, server_default=func.now(), onupdate=func.now()
    )

    __table_args__ = (UniqueConstraint("competencia", name="uq_rf_ipca_projecao_competencia"),)
