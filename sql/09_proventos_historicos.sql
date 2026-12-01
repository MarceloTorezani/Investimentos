-- Fase 2.4.2 - histórico, moeda/câmbio e auditoria de conciliação
-- Execute uma única vez após backup. Não apaga proventos existentes.

ALTER TABLE proventos
    ADD COLUMN moeda VARCHAR(3) NOT NULL DEFAULT 'BRL',
    ADD COLUMN cambio_brl DECIMAL(20,8) NULL,
    ADD COLUMN valor_bruto_brl DECIMAL(24,8) NULL,
    ADD COLUMN imposto_brl DECIMAL(24,8) NULL,
    ADD COLUMN valor_liquido_brl DECIMAL(24,8) NULL,
    ADD COLUMN imposto_confirmado TINYINT(1) NOT NULL DEFAULT 1;

-- Valores legados em BRL são preservados como BRL. Impostos informados pelo usuário
-- permanecem confirmados. Valores do yfinance em Stocks são tratados como USD.
UPDATE proventos p
LEFT JOIN ativos a ON a.id = p.ativo_id
SET p.moeda = CASE
        WHEN p.origem IN ('BUSINESSQUANT') THEN 'USD'
        WHEN p.origem = 'YFINANCE' AND a.tipo = 'STOCK' THEN 'USD'
        ELSE 'BRL'
    END,
    p.imposto_confirmado = CASE WHEN p.origem = 'MANUAL' THEN 1 ELSE 0 END;

UPDATE proventos
SET cambio_brl = 1,
    valor_bruto_brl = valor_bruto,
    imposto_brl = CASE WHEN imposto_confirmado = 1 THEN imposto ELSE NULL END,
    valor_liquido_brl = CASE WHEN imposto_confirmado = 1 THEN valor_liquido ELSE NULL END
WHERE moeda = 'BRL';

-- Para registros USD antigos, não inventamos câmbio histórico.
UPDATE proventos
SET cambio_brl = NULL,
    valor_bruto_brl = NULL,
    imposto_brl = NULL,
    valor_liquido_brl = NULL
WHERE moeda = 'USD';

ALTER TABLE proventos_sync_log
    ADD COLUMN proventos_atualizados INT NOT NULL DEFAULT 0,
    ADD COLUMN manuais_conciliados INT NOT NULL DEFAULT 0,
    ADD COLUMN legados_conciliados INT NOT NULL DEFAULT 0;

CREATE TABLE IF NOT EXISTS proventos_sync_audit (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    sync_log_id BIGINT UNSIGNED NOT NULL,
    usuario_id BIGINT UNSIGNED NOT NULL,
    ativo_id BIGINT UNSIGNED NOT NULL,
    provento_id BIGINT UNSIGNED NULL,
    origem VARCHAR(20) NOT NULL,
    acao VARCHAR(30) NOT NULL,
    chave_externa VARCHAR(64) NULL,
    detalhes TEXT NULL,
    criado_em DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    KEY idx_proventos_sync_audit_log (sync_log_id),
    KEY idx_proventos_sync_audit_usuario (usuario_id),
    KEY idx_proventos_sync_audit_ativo (ativo_id),
    KEY idx_proventos_sync_audit_provento (provento_id),
    KEY idx_proventos_sync_audit_acao (acao)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
