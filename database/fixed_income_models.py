from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Boolean, Date, DateTime, ForeignKey, Numeric, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.mysql import BIGINT
from sqlalchemy.orm import Mapped, mapped_column

from config.database import Base


class RendaFixa(Base):
    __tablename__ = "renda_fixa"

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    usuario_id: Mapped[int] = mapped_column(BIGINT(unsigned=True), ForeignKey("usuarios.id", ondelete="CASCADE"), nullable=False, index=True)
    descricao: Mapped[str] = mapped_column(String(150), nullable=False)
    produto: Mapped[str] = mapped_column(String(30), nullable=False)
    emissor: Mapped[str | None] = mapped_column(String(120), nullable=True)
    indexador: Mapped[str] = mapped_column(String(30), nullable=False)
    taxa_percentual: Mapped[Decimal | None] = mapped_column(Numeric(12, 6), nullable=True)
    data_aplicacao: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    data_vencimento: Mapped[date | None] = mapped_column(Date, nullable=True)
    liquidez: Mapped[str] = mapped_column(String(30), nullable=False, default="No vencimento")
    isento_ir: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="0")
    tesouro_titulo: Mapped[str | None] = mapped_column(String(180), nullable=True, index=True)
    valor_atual_liquido: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    observacao: Mapped[str | None] = mapped_column(Text, nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())


class RendaFixaMovimentacao(Base):
    __tablename__ = "renda_fixa_movimentacoes"

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    usuario_id: Mapped[int] = mapped_column(BIGINT(unsigned=True), ForeignKey("usuarios.id", ondelete="CASCADE"), nullable=False, index=True)
    renda_fixa_id: Mapped[int] = mapped_column(BIGINT(unsigned=True), ForeignKey("renda_fixa.id", ondelete="CASCADE"), nullable=False, index=True)
    tipo: Mapped[str] = mapped_column(String(20), nullable=False)  # APLICACAO / JUROS / AMORTIZACAO / RESGATE / IMPOSTO
    data_movimentacao: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    valor: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    quantidade: Mapped[Decimal | None] = mapped_column(Numeric(24, 10), nullable=True)
    preco_unitario: Mapped[Decimal | None] = mapped_column(Numeric(24, 10), nullable=True)
    observacao: Mapped[str | None] = mapped_column(Text, nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())


class PortfolioSnapshotRendaFixaItem(Base):
    __tablename__ = "portfolio_snapshot_renda_fixa_items"

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    snapshot_id: Mapped[int] = mapped_column(BIGINT(unsigned=True), ForeignKey("portfolio_snapshots.id", ondelete="CASCADE"), nullable=False, index=True)
    usuario_id: Mapped[int] = mapped_column(BIGINT(unsigned=True), ForeignKey("usuarios.id", ondelete="CASCADE"), nullable=False, index=True)
    renda_fixa_id: Mapped[int] = mapped_column(BIGINT(unsigned=True), ForeignKey("renda_fixa.id", ondelete="RESTRICT"), nullable=False, index=True)
    descricao: Mapped[str] = mapped_column(String(150), nullable=False)
    custo_posicao_brl: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    valor_mercado_brl: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    resultado_nao_realizado_brl: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    quantidade: Mapped[Decimal | None] = mapped_column(Numeric(24, 10), nullable=True)
    preco_unitario: Mapped[Decimal | None] = mapped_column(Numeric(24, 10), nullable=True)
    imposto_estimado_brl: Mapped[Decimal | None] = mapped_column(Numeric(24, 8), nullable=True)


class RendaFixaIndicador(Base):
    __tablename__ = "renda_fixa_indicadores_global"

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    indicador: Mapped[str] = mapped_column(String(12), nullable=False, index=True)
    data_inicio: Mapped[date] = mapped_column(Date, nullable=False)
    data_fim: Mapped[date] = mapped_column(Date, nullable=False)
    percentual: Mapped[Decimal] = mapped_column(Numeric(16, 8), nullable=False)
    criado_em: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())

    __table_args__ = (UniqueConstraint("indicador", "data_inicio", "data_fim", name="uq_rf_indicador_global_periodo"),)


class TesouroDiretoPreco(Base):
    __tablename__ = "tesouro_direto_precos_global"

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    titulo: Mapped[str] = mapped_column(String(180), nullable=False, index=True)
    rendimento_anual: Mapped[str | None] = mapped_column(String(60), nullable=True)
    preco_resgate: Mapped[Decimal] = mapped_column(Numeric(24, 10), nullable=False)
    vencimento: Mapped[date | None] = mapped_column(Date, nullable=True)
    importado_em: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now(), index=True)
