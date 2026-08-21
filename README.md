# Chatbot de Gestão de Estoque via WhatsApp

Sistema desenvolvido como Trabalho de Conclusão de Curso (TCC) — um bot integrado ao WhatsApp que permite ao gestor de uma assistência técnica consultar e gerenciar o estoque de peças diretamente pelo aplicativo, sem precisar acessar um sistema separado.

## Sobre o projeto

O bot é voltado para o dono/gestor do estoque. Ele recebe mensagens em linguagem natural (ex: *"tem tela do iPhone 12?"*), consulta o banco de dados para verificar a disponibilidade da peça e responde de acordo:

- Se a peça **não** está em estoque, o bot oferece adicionar o item a um carrinho de pedido automático, integrado com fornecedores pré-cadastrados.
- Se a peça **está** em estoque, o bot confirma a disponibilidade e pergunta se o usuário deseja dar baixa na quantidade.

O objetivo principal foi versatilidade e facilidade de uso: qualquer pessoa que já usa WhatsApp consegue operar o sistema sem treinamento adicional.

## Como funciona a busca

A busca de peças usa uma combinação de duas abordagens:

1. **RapidFuzz** — o texto digitado pelo usuário é normalizado e comparado com os dados reais do estoque por um limiar de similaridade (fuzzy matching), permitindo reconhecer buscas mesmo com erros de digitação ou termos parecidos.
2. **IA como fallback** — quando a busca por similaridade não atinge o limiar mínimo, uma IA é acionada para tentar interpretar a intenção do usuário e reconhecer o item buscado.

## Autenticação

O sistema não possui autenticação tradicional (login e senha, permissões por papel). O acesso é controlado pela própria sessão autenticada do WhatsApp via WPPConnect — ou seja, quem tem acesso ao número de WhatsApp conectado ao bot, tem acesso ao sistema.

## Tecnologias utilizadas

- **Backend:** Node.js + Express
- **Integração com WhatsApp:** [WPPConnect](https://github.com/wppconnect-team/wppconnect)
- **Banco de dados:** MySQL/MariaDB
- **Busca fuzzy:** RapidFuzz
- **Frontend:** HTML, CSS, JavaScript e Bootstrap — uma tela que simula uma conversa de WhatsApp em tempo real, usada para demonstração e testes do fluxo do bot

## Status do projeto

Este projeto foi desenvolvido e testado em ambiente de desenvolvimento (localhost). Não chegou a ser implantado em produção em uma assistência técnica real — o foco foi validar o conceito e a arquitetura da solução.

## Autoria

Desenvolvido individualmente por [Gabriel Henrique Alves](https://github.com/gabrielh063) como Trabalho de Conclusão de Curso do curso de Sistemas de Informação.
