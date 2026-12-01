-- Fase 2.10 - desdobramentos, grupamentos e bonificações globais.
-- Faça backup e execute uma única vez após as migrações anteriores, incluindo a 13.

CREATE TABLE IF NOT EXISTS eventos_corporativos (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    ativo_id BIGINT UNSIGNED NOT NULL,
    tipo VARCHAR(20) NOT NULL,
    data_evento DATE NOT NULL,
    data_com DATE NULL,
    fator DECIMAL(24,12) NOT NULL,
    valor_custo_unitario DECIMAL(24,10) NULL,
    cambio_brl DECIMAL(20,8) NOT NULL DEFAULT 1,
    origem VARCHAR(24) NOT NULL,
    chave_externa VARCHAR(64) NULL,
    observacao TEXT NULL,
    criado_em DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    atualizado_em DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_evento_corporativo_ativo_tipo_data (ativo_id, tipo, data_evento),
    UNIQUE KEY uq_evento_corporativo_chave_externa (chave_externa),
    KEY idx_eventos_corporativos_data (data_evento),
    CONSTRAINT fk_eventos_corporativos_ativo FOREIGN KEY (ativo_id)
        REFERENCES ativos(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
