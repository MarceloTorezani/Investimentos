-- Fase 2.8 - indicadores, quantidades, imposto e marcação a mercado.
-- Execute uma única vez em banco que já recebeu a migração 11 da fase 2.7.

ALTER TABLE renda_fixa
    ADD COLUMN isento_ir TINYINT(1) NOT NULL DEFAULT 0,
    ADD COLUMN tesouro_titulo VARCHAR(180) NULL,
    ADD KEY idx_renda_fixa_tesouro_titulo (tesouro_titulo);

ALTER TABLE renda_fixa_movimentacoes
    MODIFY COLUMN tipo VARCHAR(20) NOT NULL,
    ADD COLUMN quantidade DECIMAL(24,10) NULL,
    ADD COLUMN preco_unitario DECIMAL(24,10) NULL;

-- Converte os lançamentos iniciais da fase 2.7 (valor total) em um lote de uma unidade.
UPDATE renda_fixa_movimentacoes
SET quantidade = 1, preco_unitario = valor
WHERE tipo = 'APLICACAO' AND quantidade IS NULL;

-- Estima a quantidade resgatada anteriormente usando o preço médio de aquisição,
-- já que a fase 2.7 armazenava apenas o valor financeiro do resgate.
UPDATE renda_fixa_movimentacoes AS m
JOIN (
    SELECT renda_fixa_id,
           SUM(valor) / NULLIF(SUM(quantidade), 0) AS preco_medio
    FROM renda_fixa_movimentacoes
    WHERE tipo = 'APLICACAO'
    GROUP BY renda_fixa_id
) AS a ON a.renda_fixa_id = m.renda_fixa_id
SET m.quantidade = m.valor / a.preco_medio
WHERE m.tipo IN ('RESGATE', 'AMORTIZACAO') AND m.quantidade IS NULL AND a.preco_medio > 0;

ALTER TABLE portfolio_snapshot_renda_fixa_items
    ADD COLUMN quantidade DECIMAL(24,10) NULL,
    ADD COLUMN preco_unitario DECIMAL(24,10) NULL,
    ADD COLUMN imposto_estimado_brl DECIMAL(24,8) NULL;

CREATE TABLE IF NOT EXISTS renda_fixa_indicadores (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    usuario_id BIGINT UNSIGNED NOT NULL,
    indicador VARCHAR(12) NOT NULL,
    data_inicio DATE NOT NULL,
    data_fim DATE NOT NULL,
    percentual DECIMAL(16,8) NOT NULL,
    criado_em DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_rf_indicador_periodo (usuario_id, indicador, data_inicio, data_fim),
    KEY idx_rf_indicador (indicador),
    CONSTRAINT fk_rf_indicador_usuario FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS tesouro_direto_precos (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    usuario_id BIGINT UNSIGNED NOT NULL,
    titulo VARCHAR(180) NOT NULL,
    rendimento_anual VARCHAR(60) NULL,
    preco_resgate DECIMAL(24,10) NOT NULL,
    vencimento DATE NULL,
    importado_em DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    KEY idx_tesouro_preco_usuario (usuario_id),
    KEY idx_tesouro_preco_titulo (titulo),
    KEY idx_tesouro_preco_importado (importado_em),
    CONSTRAINT fk_tesouro_preco_usuario FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
