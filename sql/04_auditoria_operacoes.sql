-- Fase 2.1 - Auditoria e exclusao segura de operacoes
-- Pode ser executado no MySQL da Hostinger.

CREATE TABLE IF NOT EXISTS auditoria_operacoes (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    usuario_id BIGINT UNSIGNED NOT NULL,
    operacao_id BIGINT UNSIGNED NULL,
    acao VARCHAR(20) NOT NULL,
    dados_antes JSON NULL,
    dados_depois JSON NULL,
    criado_em DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    KEY idx_auditoria_usuario (usuario_id),
    KEY idx_auditoria_operacao (operacao_id),
    KEY idx_auditoria_acao (acao),
    KEY idx_auditoria_data (criado_em),
    CONSTRAINT fk_auditoria_usuario FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
