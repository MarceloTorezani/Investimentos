from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Date, DateTime, ForeignKey, Index, Numeric, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.mysql import BIGINT
from sqlalchemy.orm import Mapped, mapped_column

from config.database import Base


class CashMovement(Base):
    __tablename__ = "movimentacoes_caixa"

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    usuario_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("usuarios.id", ondelete="CASCADE"), nullable=False, index=True
    )
    data_movimentacao: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    tipo: Mapped[str] = mapped_column(String(24), nullable=False, index=True)
    moeda: Mapped[str] = mapped_column(String(3), nullable=False)
    valor: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    cambio_brl: Mapped[Decimal | None] = mapped_column(Numeric(20, 8), nullable=True)
    valor_brl: Mapped[Decimal | None] = mapped_column(Numeric(24, 8), nullable=True)
    origem_tipo: Mapped[str] = mapped_column(String(24), nullable=False)
    origem_id: Mapped[int | None] = mapped_column(BIGINT(unsigned=True), nullable=True)
    fluxo_externo: Mapped[bool] = mapped_column(nullable=False, server_default="0")
    descricao: Mapped[str] = mapped_column(String(180), nullable=False)
    observacao: Mapped[str | None] = mapped_column(Text, nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())

    __table_args__ = (
        UniqueConstraint("usuario_id", "origem_tipo", "origem_id", name="uq_caixa_origem_usuario"),
        Index("idx_caixa_usuario_data", "usuario_id", "data_movimentacao"),
        Index("idx_caixa_usuario_moeda", "usuario_id", "moeda"),
    )
