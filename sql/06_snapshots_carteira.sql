CREATE TABLE IF NOT EXISTS portfolio_snapshots (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    usuario_id BIGINT UNSIGNED NOT NULL,
    data_snapshot DATE NOT NULL,
    capturado_em DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    patrimonio_brl DECIMAL(24,8) NOT NULL,
    custo_posicoes_brl DECIMAL(24,8) NOT NULL,
    resultado_realizado_brl DECIMAL(24,8) NOT NULL,
    resultado_nao_realizado_brl DECIMAL(24,8) NOT NULL,
    resultado_total_brl DECIMAL(24,8) NOT NULL,
    rentabilidade_pct DECIMAL(18,8) NOT NULL,
    total_compras_brl DECIMAL(24,8) NOT NULL,
    total_vendas_brl DECIMAL(24,8) NOT NULL,
    usd_brl DECIMAL(20,8) NULL,
    PRIMARY KEY (id),
    UNIQUE KEY uq_portfolio_snapshot_usuario_data (usuario_id, data_snapshot),
    KEY idx_portfolio_snapshot_data (data_snapshot),
    CONSTRAINT fk_portfolio_snapshot_usuario
        FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS portfolio_snapshot_items (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    snapshot_id BIGINT UNSIGNED NOT NULL,
    usuario_id BIGINT UNSIGNED NOT NULL,
    ativo_id BIGINT UNSIGNED NOT NULL,
    codigo VARCHAR(20) NOT NULL,
    tipo VARCHAR(20) NOT NULL,
    moeda VARCHAR(3) NOT NULL,
    quantidade DECIMAL(24,8) NOT NULL,
    custo_posicao_brl DECIMAL(24,8) NOT NULL,
    custo_medio_original DECIMAL(24,8) NOT NULL,
    cotacao_original DECIMAL(24,8) NULL,
    cotacao_brl DECIMAL(24,8) NULL,
    valor_mercado_brl DECIMAL(24,8) NOT NULL,
    resultado_nao_realizado_brl DECIMAL(24,8) NOT NULL,
    rentabilidade_pct DECIMAL(18,8) NULL,
    peso_carteira_pct DECIMAL(18,8) NOT NULL,
    variacao_dia_pct DECIMAL(18,8) NULL,
    PRIMARY KEY (id),
    KEY idx_snapshot_items_snapshot (snapshot_id),
    KEY idx_snapshot_items_usuario (usuario_id),
    KEY idx_snapshot_items_ativo (ativo_id),
    CONSTRAINT fk_snapshot_items_snapshot
        FOREIGN KEY (snapshot_id) REFERENCES portfolio_snapshots(id) ON DELETE CASCADE,
    CONSTRAINT fk_snapshot_items_usuario
        FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE,
    CONSTRAINT fk_snapshot_items_ativo
        FOREIGN KEY (ativo_id) REFERENCES ativos(id) ON DELETE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
