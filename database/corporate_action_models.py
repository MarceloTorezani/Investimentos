from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Date, DateTime, ForeignKey, Numeric, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.mysql import BIGINT
from sqlalchemy.orm import Mapped, mapped_column, relationship

from config.database import Base


class CorporateAction(Base):
    """Corporate actions shared by every investor account."""

    __tablename__ = "eventos_corporativos"

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    ativo_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("ativos.id", ondelete="CASCADE"), nullable=False, index=True
    )
    tipo: Mapped[str] = mapped_column(String(20), nullable=False)
    data_evento: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    data_com: Mapped[date | None] = mapped_column(Date, nullable=True)
    fator: Mapped[Decimal] = mapped_column(Numeric(24, 12), nullable=False)
    # Price assigned to each bonus share, in the asset's trading currency.
    valor_custo_unitario: Mapped[Decimal | None] = mapped_column(Numeric(24, 10), nullable=True)
    cambio_brl: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False, default=1, server_default="1")
    origem: Mapped[str] = mapped_column(String(24), nullable=False)
    chave_externa: Mapped[str | None] = mapped_column(String(64), nullable=True, unique=True)
    observacao: Mapped[str | None] = mapped_column(Text, nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())
    atualizado_em: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now(), onupdate=func.now())

    ativo = relationship("Ativo")
    __table_args__ = (
        UniqueConstraint("ativo_id", "tipo", "data_evento", name="uq_evento_corporativo_ativo_tipo_data"),
    )
