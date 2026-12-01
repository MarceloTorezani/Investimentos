-- Fase 2.4 - sincronizacao automatica de proventos
-- Execute UMA VEZ no MySQL existente da Hostinger.

ALTER TABLE proventos
    MODIFY COLUMN data_pagamento DATE NULL,
    ADD COLUMN IF NOT EXISTS chave_externa VARCHAR(64) NULL,
    ADD COLUMN IF NOT EXISTS status VARCHAR(20) NOT NULL DEFAULT 'PAGO';

ALTER TABLE proventos
    ADD UNIQUE KEY uq_proventos_chave_externa (chave_externa),
    ADD KEY idx_proventos_status (status),
    ADD KEY idx_proventos_origem (origem);

CREATE TABLE IF NOT EXISTS proventos_sync_log (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    iniciado_em DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    finalizado_em DATETIME NULL,
    status VARCHAR(20) NOT NULL,
    ativos_consultados INT NOT NULL DEFAULT 0,
    eventos_consultados INT NOT NULL DEFAULT 0,
    proventos_criados INT NOT NULL DEFAULT 0,
    eventos_ignorados INT NOT NULL DEFAULT 0,
    erros INT NOT NULL DEFAULT 0,
    mensagem TEXT NULL,
    PRIMARY KEY (id),
    KEY idx_proventos_sync_status (status),
    KEY idx_proventos_sync_iniciado (iniciado_em)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
