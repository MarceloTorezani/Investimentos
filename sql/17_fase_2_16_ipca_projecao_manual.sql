-- Fase 2.16 - projeções mensais globais de IPCA cadastradas pela administração.
-- Faça backup antes da execução. Instalações novas criam a tabela pelo init_db().

CREATE TABLE IF NOT EXISTS renda_fixa_ipca_projecoes_global (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    competencia DATE NOT NULL,
    percentual NUMERIC(12, 6) NOT NULL,
    observacao VARCHAR(255) NULL,
    atualizado_por BIGINT UNSIGNED NULL,
    criado_em DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    atualizado_em DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_rf_ipca_projecao_competencia (competencia),
    KEY ix_renda_fixa_ipca_projecoes_global_atualizado_por (atualizado_por),
    CONSTRAINT fk_rf_ipca_projecao_admin
        FOREIGN KEY (atualizado_por) REFERENCES usuarios(id) ON DELETE SET NULL
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
