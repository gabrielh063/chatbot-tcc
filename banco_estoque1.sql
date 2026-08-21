
use estoque	

show tables

SELECT * FROM fornecedor_chats ORDER BY id DESC;

select * from conversas

select * from catalogo_produtos  	

select * from estoque_fisico

drop table mensagens_processadas

CREATE TABLE IF NOT EXISTS mensagens_processadas (
    id INT AUTO_INCREMENT PRIMARY KEY,
    message_id VARCHAR(120) NOT NULL,
    chat_id VARCHAR(120) NULL,
    fornecedor_id INT NULL,
    payload_texto TEXT NULL,
    created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uniq_message_id (message_id),
    KEY idx_chat_id (chat_id),
    KEY idx_fornecedor_id (fornecedor_id)
);

select * from pedidos_fornecedor

select * from solicitacoes_nao_cadastradas

ALTER TABLE fornecedor_chats
ADD COLUMN lid_chat_id VARCHAR(100) NULL;

CREATE TABLE mensagens_processadas (
    id INT AUTO_INCREMENT PRIMARY KEY,
    message_id VARCHAR(120) NOT NULL,
    chat_id VARCHAR(120) NULL,
    created_at DATETIME DEFAULT CURRENT_TIMESTAMP,
    UNIQUE KEY uniq_message_id (message_id)
);

UPDATE pedidos_fornecedor
SET status = 'AGUARDANDO_RESPOSTA'
WHERE status = 'ENVIADO';

ALTER TABLE pedidos_fornecedor
ADD COLUMN texto_resposta_fornecedor TEXT NULL;

ALTER TABLE pedidos_fornecedor
ADD COLUMN resposta_fornecedor VARCHAR(30) NULL,
ADD COLUMN finalizado_em DATETIME NULL,
ADD COLUMN created_at DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
ADD COLUMN processado_em DATETIME NULL,
ADD COLUMN texto_resposta_fornecedor TEXT NULL;

ALTER TABLE pedidos_fornecedor
ADD COLUMN mensagem_fornecedor_enviada_em DATETIME NULL,
ADD COLUMN mensagem_fornecedor_id VARCHAR(100) NULL,
ADD COLUMN processado_em DATETIME NULL;

CREATE INDEX idx_fornecedor_chats_chat_id ON fornecedor_chats (chat_id);
CREATE INDEX idx_fornecedor_chats_lid_chat_id ON fornecedor_chats (lid_chat_id);
CREATE INDEX idx_fornecedor_chats_telefone_digits ON fornecedor_chats (telefone_digits);

SELECT produto FROM catalogo_produtos
WHERE produto LIKE '%%';

SELECT * FROM solicitacoes_nao_cadastradas ORDER BY id DESC LIMIT 5;

CREATE TABLE fornecedor_chats (
    id INT AUTO_INCREMENT PRIMARY KEY,
    fornecedor_id INT NOT NULL,
    chat_id VARCHAR(100) NOT NULL,
    telefone_digits VARCHAR(20),
    UNIQUE KEY uniq_fornecedor (fornecedor_id),
    KEY idx_chat (chat_id),
    KEY idx_tel (telefone_digits)
);

UPDATE pedidos_fornecedor SET status = 'AGUARDANDO_RESPOSTA' WHERE status = 'ENVIADO';

ALTER TABLE conversas
ADD COLUMN ativo TINYINT DEFAULT 1;

UPDATE fornecedores
SET telefone_digits = REPLACE(REPLACE(REPLACE(REPLACE(whatsapp, '(', ''), ')', ''), '-', ''), ' ', '');

ALTER TABLE pedidos_fornecedor
ADD COLUMN resposta_fornecedor VARCHAR(20) NULL,
ADD COLUMN finalizado_em DATETIME NULL;

describe fornecedor_chats





USE estoque;

SET FOREIGN_KEY_CHECKS = 0;

DROP PROCEDURE IF EXISTS limpar_banco;

DELIMITER $$

CREATE PROCEDURE limpar_banco()
BEGIN
    DECLARE terminou INT DEFAULT 0;
    DECLARE nome_tabela VARCHAR(255);

    DECLARE cursor_tabelas CURSOR FOR
        SELECT table_name
        FROM information_schema.tables
        WHERE table_schema = DATABASE()
          AND table_type = 'BASE TABLE';

    DECLARE CONTINUE HANDLER FOR NOT FOUND SET terminou = 1;

    OPEN cursor_tabelas;

    loop_tabelas: LOOP
        FETCH cursor_tabelas INTO nome_tabela;

        IF terminou = 1 THEN
            LEAVE loop_tabelas;
        END IF;

        SET @sql = CONCAT('TRUNCATE TABLE `', nome_tabela, '`');
        PREPARE stmt FROM @sql;
        EXECUTE stmt;
        DEALLOCATE PREPARE stmt;
    END LOOP;

    CLOSE cursor_tabelas;
END$$

DELIMITER ;

CALL limpar_banco();

DROP PROCEDURE IF EXISTS limpar_banco;

SET FOREIGN_KEY_CHECKS = 1;