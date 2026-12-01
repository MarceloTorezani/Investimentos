-- Fase 2 - Ações, FIIs, Stocks e BDRs
-- Execute este script apenas se quiser criar manualmente as tabelas.
-- A aplicação também cria as tabelas novas automaticamente via SQLAlchemy.

CREATE TABLE IF NOT EXISTS ativos (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    codigo VARCHAR(20) NOT NULL,
    nome VARCHAR(150) NULL,
    tipo VARCHAR(20) NOT NULL,
    mercado VARCHAR(20) NOT NULL,
    moeda VARCHAR(3) NOT NULL DEFAULT 'BRL',
    ativo TINYINT(1) NOT NULL DEFAULT 1,
    criado_em DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_ativo_codigo_mercado (codigo, mercado),
    KEY idx_ativos_codigo (codigo),
    KEY idx_ativos_tipo (tipo)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

CREATE TABLE IF NOT EXISTS operacoes (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    usuario_id BIGINT UNSIGNED NOT NULL,
    ativo_id BIGINT UNSIGNED NOT NULL,
    tipo VARCHAR(10) NOT NULL,
    data_operacao DATE NOT NULL,
    quantidade DECIMAL(20,8) NOT NULL,
    preco_unitario DECIMAL(20,8) NOT NULL,
    taxas DECIMAL(20,8) NOT NULL DEFAULT 0,
    moeda VARCHAR(3) NOT NULL,
    cambio_brl DECIMAL(20,8) NOT NULL DEFAULT 1,
    valor_bruto DECIMAL(20,8) NOT NULL,
    valor_total DECIMAL(20,8) NOT NULL,
    observacao TEXT NULL,
    criado_em DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    KEY idx_operacoes_usuario (usuario_id),
    KEY idx_operacoes_ativo (ativo_id),
    KEY idx_operacoes_data (data_operacao),
    CONSTRAINT fk_operacoes_usuario FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE,
    CONSTRAINT fk_operacoes_ativo FOREIGN KEY (ativo_id) REFERENCES ativos(id) ON DELETE RESTRICT
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;
