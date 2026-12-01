-- Fase 2.9 - indicadores e preços do Tesouro Direto globais, com manutenção administrativa.
-- Faça backup do banco antes de executar. Rode uma única vez após a migração 12.

ALTER TABLE usuarios
    ADD COLUMN eh_admin TINYINT(1) NOT NULL DEFAULT 0;

CREATE TABLE IF NOT EXISTS renda_fixa_indicadores_global (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    indicador VARCHAR(12) NOT NULL,
    data_inicio DATE NOT NULL,
    data_fim DATE NOT NULL,
    percentual DECIMAL(16,8) NOT NULL,
    criado_em DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    UNIQUE KEY uq_rf_indicador_global_periodo (indicador, data_inicio, data_fim),
    KEY idx_rf_indicador_global (indicador)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Em intervalos iguais ou parcialmente sobrepostos, mantém a versão mais
-- recente. Isso evita duplicar a aplicação de taxas nos dias em conflito.
INSERT INTO renda_fixa_indicadores_global
    (indicador, data_inicio, data_fim, percentual, criado_em)
SELECT i.indicador, i.data_inicio, i.data_fim, i.percentual, i.criado_em
FROM renda_fixa_indicadores AS i
WHERE NOT EXISTS (
    SELECT 1
    FROM renda_fixa_indicadores AS newer
    WHERE newer.indicador = i.indicador
      AND newer.id > i.id
      AND newer.data_inicio <= i.data_fim
      AND newer.data_fim >= i.data_inicio
)
ON DUPLICATE KEY UPDATE
    percentual = VALUES(percentual), criado_em = VALUES(criado_em);

CREATE TABLE IF NOT EXISTS tesouro_direto_precos_global (
    id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT,
    titulo VARCHAR(180) NOT NULL,
    rendimento_anual VARCHAR(60) NULL,
    preco_resgate DECIMAL(24,10) NOT NULL,
    vencimento DATE NULL,
    importado_em DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    PRIMARY KEY (id),
    KEY idx_tesouro_preco_global_titulo (titulo),
    KEY idx_tesouro_preco_global_importado (importado_em)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4 COLLATE=utf8mb4_unicode_ci;

-- Copia somente a importação mais recente existente, compartilhando o catálogo
-- mais atual entre todos os usuários. DISTINCT elimina cópias idênticas.
INSERT INTO tesouro_direto_precos_global
    (titulo, rendimento_anual, preco_resgate, vencimento, importado_em)
SELECT DISTINCT p.titulo, p.rendimento_anual, p.preco_resgate, p.vencimento, p.importado_em
FROM tesouro_direto_precos AS p
JOIN (SELECT MAX(importado_em) AS importado_em FROM tesouro_direto_precos) AS latest
  ON latest.importado_em = p.importado_em;

-- Os dados antigos foram migrados para as tabelas globais.
DROP TABLE tesouro_direto_precos;
DROP TABLE renda_fixa_indicadores;
