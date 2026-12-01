USE investimentos;

-- Execute este script se as tabelas da Fase 1.1 ja tiverem sido criadas
-- com tipos de ID diferentes. Ele alinha a FK ao usuarios.id BIGINT UNSIGNED.

ALTER TABLE usuarios
    ENGINE=InnoDB;

ALTER TABLE usuarios
    MODIFY COLUMN id BIGINT UNSIGNED NOT NULL AUTO_INCREMENT;

-- Se password_resets ainda nao existir, nao execute o ALTER abaixo.
-- A aplicacao corrigida criara a tabela com o tipo correto.

-- Caso a tabela exista sem a FK correta:
-- ALTER TABLE password_resets DROP FOREIGN KEY fk_password_resets_usuario;
-- ALTER TABLE password_resets MODIFY COLUMN usuario_id BIGINT UNSIGNED NOT NULL;
-- ALTER TABLE password_resets ADD CONSTRAINT fk_password_resets_usuario
--     FOREIGN KEY (usuario_id) REFERENCES usuarios(id) ON DELETE CASCADE;
