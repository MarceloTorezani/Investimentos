from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Date, DateTime, ForeignKey, Numeric, String, UniqueConstraint, func
from sqlalchemy.dialects.mysql import BIGINT
from sqlalchemy.orm import Mapped, mapped_column, relationship

from config.database import Base


class PortfolioSnapshot(Base):
    __tablename__ = "portfolio_snapshots"

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    usuario_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("usuarios.id", ondelete="CASCADE"), nullable=False, index=True
    )
    data_snapshot: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    capturado_em: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())
    patrimonio_brl: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    custo_posicoes_brl: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    resultado_realizado_brl: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    resultado_nao_realizado_brl: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    resultado_total_brl: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    rentabilidade_pct: Mapped[Decimal] = mapped_column(Numeric(18, 8), nullable=False)
    total_compras_brl: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    total_vendas_brl: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    usd_brl: Mapped[Decimal | None] = mapped_column(Numeric(20, 8), nullable=True)
    saldo_caixa_brl: Mapped[Decimal | None] = mapped_column(Numeric(24, 8), nullable=True)
    saldo_caixa_usd: Mapped[Decimal | None] = mapped_column(Numeric(24, 8), nullable=True)

    itens: Mapped[list["PortfolioSnapshotItem"]] = relationship(
        back_populates="snapshot", cascade="all, delete-orphan"
    )

    __table_args__ = (
        UniqueConstraint("usuario_id", "data_snapshot", name="uq_portfolio_snapshot_usuario_data"),
    )


class PortfolioSnapshotItem(Base):
    __tablename__ = "portfolio_snapshot_items"

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    snapshot_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("portfolio_snapshots.id", ondelete="CASCADE"), nullable=False, index=True
    )
    usuario_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("usuarios.id", ondelete="CASCADE"), nullable=False, index=True
    )
    ativo_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("ativos.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    codigo: Mapped[str] = mapped_column(String(20), nullable=False)
    tipo: Mapped[str] = mapped_column(String(20), nullable=False)
    moeda: Mapped[str] = mapped_column(String(3), nullable=False)
    quantidade: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    custo_posicao_brl: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    custo_medio_original: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    cotacao_original: Mapped[Decimal | None] = mapped_column(Numeric(24, 8), nullable=True)
    cotacao_brl: Mapped[Decimal | None] = mapped_column(Numeric(24, 8), nullable=True)
    valor_mercado_brl: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    resultado_nao_realizado_brl: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    rentabilidade_pct: Mapped[Decimal | None] = mapped_column(Numeric(18, 8), nullable=True)
    peso_carteira_pct: Mapped[Decimal] = mapped_column(Numeric(18, 8), nullable=False)
    variacao_dia_pct: Mapped[Decimal | None] = mapped_column(Numeric(18, 8), nullable=True)

    snapshot: Mapped[PortfolioSnapshot] = relationship(back_populates="itens")
