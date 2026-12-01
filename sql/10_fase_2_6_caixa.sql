-- Fase 2.6 - livro-caixa em BRL e USD
-- Execute uma única vez em bancos já existentes, após backup.
-- Em uma instalação nova, init_db() cria as tabelas e colunas automaticamente.

CREATE TABLE IF NOT EXISTS movimentacoes_caixa (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    usuario_id BIGINT UNSIGNED NOT NULL,
    data_movimentacao DATE NOT NULL,
    tipo VARCHAR(24) NOT NULL,
    moeda VARCHAR(3) NOT NULL,
    valor DECIMAL(24,8) NOT NULL,
    cambio_brl DECIMAL(20,8) NULL,
    valor_brl DECIMAL(24,8) NULL,
    origem_tipo VARCHAR(24) NOT NULL,
    origem_id BIGINT UNSIGNED NULL,
    fluxo_externo TINYINT(1) NOT NULL DEFAULT 0,
    descricao VARCHAR(180) NOT NULL,
    observacao TEXT NULL,
    criado_em DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_caixa_origem_usuario (usuario_id, origem_tipo, origem_id),
    KEY idx_movimentacoes_caixa_usuario (usuario_id),
    KEY idx_movimentacoes_caixa_data (data_movimentacao),
    KEY idx_caixa_usuario_data (usuario_id, data_movimentacao),
    KEY idx_caixa_usuario_moeda (usuario_id, moeda),
    CONSTRAINT fk_movimentacoes_caixa_usuario
        FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

ALTER TABLE portfolio_snapshots
    ADD COLUMN saldo_caixa_brl DECIMAL(24,8) NULL,
    ADD COLUMN saldo_caixa_usd DECIMAL(24,8) NULL;

-- Depois de executar esta migração, preencha o livro-caixa existente com:
-- python scripts/initialize_cash_ledger.py
