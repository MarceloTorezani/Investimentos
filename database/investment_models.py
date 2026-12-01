from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Date, DateTime, ForeignKey, Numeric, String, Text, UniqueConstraint, func, JSON
from sqlalchemy.dialects.mysql import BIGINT
from sqlalchemy.orm import Mapped, mapped_column, relationship

from config.database import Base


class Ativo(Base):
    __tablename__ = "ativos"

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    codigo: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    nome: Mapped[str | None] = mapped_column(String(150), nullable=True)
    tipo: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    mercado: Mapped[str] = mapped_column(String(20), nullable=False)
    moeda: Mapped[str] = mapped_column(String(3), nullable=False, server_default="BRL")
    ativo: Mapped[bool] = mapped_column(nullable=False, server_default="1")
    criado_em: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())

    operacoes: Mapped[list["Operacao"]] = relationship(back_populates="ativo")
    __table_args__ = (UniqueConstraint("codigo", "mercado", name="uq_ativo_codigo_mercado"),)


class Operacao(Base):
    __tablename__ = "operacoes"

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    usuario_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("usuarios.id", ondelete="CASCADE"), nullable=False, index=True
    )
    ativo_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("ativos.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    tipo: Mapped[str] = mapped_column(String(10), nullable=False)  # COMPRA / VENDA
    data_operacao: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    quantidade: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False)
    preco_unitario: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False)
    taxas: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False, server_default="0")
    moeda: Mapped[str] = mapped_column(String(3), nullable=False)
    cambio_brl: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False, server_default="1")
    valor_bruto: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False)
    valor_total: Mapped[Decimal] = mapped_column(Numeric(20, 8), nullable=False)
    observacao: Mapped[str | None] = mapped_column(Text, nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())

    ativo: Mapped[Ativo] = relationship(back_populates="operacoes")

    @property
    def valor_total_brl(self) -> Decimal:
        return self.valor_total * self.cambio_brl


class AuditoriaOperacao(Base):
    __tablename__ = "auditoria_operacoes"

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    usuario_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("usuarios.id", ondelete="CASCADE"), nullable=False, index=True
    )
    # Mantido sem FK de propósito: o ID da operação excluída continua preservado na auditoria.
    operacao_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True), nullable=True, index=True
    )
    acao: Mapped[str] = mapped_column(String(20), nullable=False, index=True)
    dados_antes: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    dados_depois: Mapped[dict | None] = mapped_column(JSON, nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now(), index=True)
