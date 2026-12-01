-- Fase 2.7 - cadastro e acompanhamento manual de renda fixa
-- Faça backup antes de executar em um banco existente. Em instalações novas,
-- init_db() cria as tabelas automaticamente.

CREATE TABLE IF NOT EXISTS renda_fixa (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    usuario_id BIGINT UNSIGNED NOT NULL,
    descricao VARCHAR(150) NOT NULL,
    produto VARCHAR(30) NOT NULL,
    emissor VARCHAR(120) NULL,
    indexador VARCHAR(30) NOT NULL,
    taxa_percentual DECIMAL(12,6) NULL,
    data_aplicacao DATE NOT NULL,
    data_vencimento DATE NULL,
    liquidez VARCHAR(30) NOT NULL DEFAULT 'No vencimento',
    valor_atual_liquido DECIMAL(24,8) NOT NULL,
    observacao TEXT NULL,
    criado_em DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    KEY idx_renda_fixa_usuario (usuario_id),
    KEY idx_renda_fixa_aplicacao (data_aplicacao),
    CONSTRAINT fk_renda_fixa_usuario FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS renda_fixa_movimentacoes (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    usuario_id BIGINT UNSIGNED NOT NULL,
    renda_fixa_id BIGINT UNSIGNED NOT NULL,
    tipo VARCHAR(12) NOT NULL,
    data_movimentacao DATE NOT NULL,
    valor DECIMAL(24,8) NOT NULL,
    observacao TEXT NULL,
    criado_em DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    KEY idx_renda_fixa_mov_usuario (usuario_id),
    KEY idx_renda_fixa_mov_data (data_movimentacao),
    KEY idx_renda_fixa_mov_contrato (renda_fixa_id),
    CONSTRAINT fk_renda_fixa_mov_usuario FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE,
    CONSTRAINT fk_renda_fixa_mov_contrato FOREIGN KEY (renda_fixa_id) REFERENCES renda_fixa(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS portfolio_snapshot_renda_fixa_items (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    snapshot_id BIGINT UNSIGNED NOT NULL,
    usuario_id BIGINT UNSIGNED NOT NULL,
    renda_fixa_id BIGINT UNSIGNED NOT NULL,
    descricao VARCHAR(150) NOT NULL,
    custo_posicao_brl DECIMAL(24,8) NOT NULL,
    valor_mercado_brl DECIMAL(24,8) NOT NULL,
    resultado_nao_realizado_brl DECIMAL(24,8) NOT NULL,
    PRIMARY KEY (id),
    KEY idx_snapshot_rf_usuario (usuario_id),
    KEY idx_snapshot_rf_snapshot (snapshot_id),
    KEY idx_snapshot_rf_investimento (renda_fixa_id),
    CONSTRAINT fk_snapshot_rf_snapshot FOREIGN KEY (snapshot_id) REFERENCES portfolio_snapshots(id) ON DELETE CASCADE,
    CONSTRAINT fk_snapshot_rf_usuario FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE,
    CONSTRAINT fk_snapshot_rf_investimento FOREIGN KEY (renda_fixa_id) REFERENCES renda_fixa(id) ON DELETE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
