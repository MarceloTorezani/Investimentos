from datetime import date, datetime
from decimal import Decimal

from sqlalchemy import Date, DateTime, ForeignKey, Numeric, String, Text, UniqueConstraint, func
from sqlalchemy.dialects.mysql import BIGINT
from sqlalchemy.orm import Mapped, mapped_column, relationship

from config.database import Base


class Provento(Base):
    __tablename__ = "proventos"

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    usuario_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("usuarios.id", ondelete="CASCADE"), nullable=False, index=True
    )
    ativo_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("ativos.id", ondelete="RESTRICT"), nullable=False, index=True
    )
    tipo: Mapped[str] = mapped_column(String(30), nullable=False, index=True)
    data_com: Mapped[date | None] = mapped_column(Date, nullable=True, index=True)
    data_ex: Mapped[date | None] = mapped_column(Date, nullable=True, index=True)
    data_pagamento: Mapped[date | None] = mapped_column(Date, nullable=True, index=True)
    quantidade_base: Mapped[Decimal | None] = mapped_column(Numeric(24, 8), nullable=True)
    valor_por_unidade: Mapped[Decimal | None] = mapped_column(Numeric(24, 8), nullable=True)
    valor_bruto: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    imposto: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False, server_default="0")
    valor_liquido: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    moeda: Mapped[str] = mapped_column(String(3), nullable=False, server_default="BRL")
    cambio_brl: Mapped[Decimal | None] = mapped_column(Numeric(20, 8), nullable=True)
    valor_bruto_brl: Mapped[Decimal | None] = mapped_column(Numeric(24, 8), nullable=True)
    imposto_brl: Mapped[Decimal | None] = mapped_column(Numeric(24, 8), nullable=True)
    valor_liquido_brl: Mapped[Decimal | None] = mapped_column(Numeric(24, 8), nullable=True)
    imposto_confirmado: Mapped[bool] = mapped_column(nullable=False, server_default="1")
    observacao: Mapped[str | None] = mapped_column(Text, nullable=True)
    origem: Mapped[str] = mapped_column(String(20), nullable=False, server_default="MANUAL", index=True)
    chave_externa: Mapped[str | None] = mapped_column(String(64), nullable=True, unique=True, index=True)
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="PAGO", index=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())
    atualizado_em: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now(), onupdate=func.now())

    ativo = relationship("Ativo")
    reinvestimentos = relationship("ReinvestimentoProvento", back_populates="provento", cascade="all, delete-orphan")


class ReinvestimentoProvento(Base):
    __tablename__ = "reinvestimentos_proventos"

    id: Mapped[int] = mapped_column(BIGINT(unsigned=True), primary_key=True, autoincrement=True)
    usuario_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("usuarios.id", ondelete="CASCADE"), nullable=False, index=True
    )
    provento_id: Mapped[int] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("proventos.id", ondelete="CASCADE"), nullable=False, index=True
    )
    operacao_id: Mapped[int | None] = mapped_column(
        BIGINT(unsigned=True), ForeignKey("operacoes.id", ondelete="SET NULL"), nullable=True, index=True
    )
    data_reinvestimento: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    valor_reinvestido: Mapped[Decimal] = mapped_column(Numeric(24, 8), nullable=False)
    observacao: Mapped[str | None] = mapped_column(Text, nullable=True)
    criado_em: Mapped[datetime] = mapped_column(DateTime, nullable=False, server_default=func.now())

    provento = relationship("Provento", back_populates="reinvestimentos")

    __table_args__ = (
        UniqueConstraint(
            "usuario_id", "provento_id", "operacao_id", "data_reinvestimento",
            name="uq_reinvestimento_provento_operacao_data",
        ),
    )
