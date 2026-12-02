-- Fase 2.11 - fontes automáticas BRAPI para indicadores e Tesouro Direto.
-- Faça backup e execute uma vez após as migrações 12, 13 e 14.

ALTER TABLE renda_fixa
    ADD COLUMN tesouro_symbol VARCHAR(80) NULL,
    ADD KEY idx_renda_fixa_tesouro_symbol (tesouro_symbol);

-- SELIC/CDI/IPCA e preços do Tesouro passam a ser consultados diretamente na BRAPI.
-- A aplicação deixa de persistir séries macroeconômicas e cotações importadas.
DROP TABLE IF EXISTS renda_fixa_indicadores_global;
DROP TABLE IF EXISTS tesouro_direto_precos_global;
