// importarFornecedor.js
require('dotenv').config();
const path = require('path');
const fs = require('fs');
const xlsx = require('xlsx');
const mysql = require('mysql2/promise');

function normalizeText(s) {
  return String(s ?? '').trim().replace(/\s+/g, ' ');
}

function parsePreco(v) {
  // Aceita: 89.90, "89,90", "R$ 89,90"
  const raw = String(v ?? '').trim();
  if (!raw) return 0.0;
  const cleaned = raw
    .replace(/[R$\s]/g, '')
    .replace(/\./g, '')      // remove separador de milhar
    .replace(',', '.');      // vírgula -> ponto
  const n = Number(cleaned);
  return Number.isFinite(n) ? n : 0.0;
}

function pickHeaderMap(headers) {
  const norm = (h) => normalizeText(h).toLowerCase();
  const map = {};
  for (const h of headers) {
    const nh = norm(h);
    if (nh === 'produto' || nh === 'produtos' || nh === 'peça' || nh === 'peca') map.produto = h;
    if (nh === 'categoria' || nh === 'tipo') map.categoria = h;
    if (nh === 'preco_custo' || nh === 'preço' || nh === 'preco' || nh === 'custo' || nh === 'preço de custo') map.preco = h;
  }
  return map;
}

async function main() {
  const fileArg = process.argv[2];
  const filePath = fileArg
    ? path.resolve(process.cwd(), fileArg)
    : path.resolve(process.cwd(), 'estoque_fornecedor_pecas_celulares.xlsx');

  if (!fs.existsSync(filePath)) {
    console.error(`❌ Arquivo não encontrado: ${filePath}`);
    console.error(`Uso: node importarFornecedor.js <caminho/arquivo.xlsx>`);
    process.exit(1);
  }

  const dbConfig = {
    host: process.env.DB_HOST,
    user: process.env.DB_USER,
    password: process.env.DB_PASS,
    database: process.env.DB_NAME,
    port: Number(process.env.DB_PORT || 3306),
  };

  const workbook = xlsx.readFile(filePath);
  const sheetName = workbook.SheetNames[0];
  const sheet = workbook.Sheets[sheetName];
  const rows = xlsx.utils.sheet_to_json(sheet, { defval: '' });

  if (!rows.length) {
    console.error('❌ Planilha vazia.');
    process.exit(1);
  }

  const headers = Object.keys(rows[0]);
  const headerMap = pickHeaderMap(headers);

  if (!headerMap.produto || !headerMap.categoria || !headerMap.preco) {
    console.error('❌ Não encontrei as colunas obrigatórias: produto, categoria, preco_custo.');
    console.error('Headers encontrados:', headers);
    process.exit(1);
  }

  const conn = await mysql.createConnection(dbConfig);

  // UPSERT catálogo com preço
  const upsertCatalogo = `
    INSERT INTO catalogo_produtos (produto, categoria, preco_custo)
    VALUES (?, ?, ?)
    ON DUPLICATE KEY UPDATE
      categoria = VALUES(categoria),
      preco_custo = VALUES(preco_custo)
  `;

  // Garantir no estoque (quantidade não mexe)
  const ensureEstoque = `
    INSERT INTO estoque_fisico (produto, quantidade)
    VALUES (?, 0)
    ON DUPLICATE KEY UPDATE produto = VALUES(produto)
  `;

  let catInseridos = 0, catAtualizados = 0;
  let estCriados = 0, estJaExistiam = 0;
  let ignorados = 0;

  await conn.beginTransaction();
  try {
    for (let i = 0; i < rows.length; i++) {
      const raw = rows[i];
      const produto = normalizeText(raw[headerMap.produto]);
      const categoria = normalizeText(raw[headerMap.categoria]).toUpperCase();
      const preco = parsePreco(raw[headerMap.preco]);

      if (!produto || !categoria) {
        ignorados++;
        continue;
      }

      const [existsCat] = await conn.execute(
        'SELECT id FROM catalogo_produtos WHERE produto = ? LIMIT 1',
        [produto]
      );

      await conn.execute(upsertCatalogo, [produto, categoria, preco]);

      if (existsCat.length === 0) catInseridos++;
      else catAtualizados++;

      const [existsEst] = await conn.execute(
        'SELECT id FROM estoque_fisico WHERE produto = ? LIMIT 1',
        [produto]
      );

      await conn.execute(ensureEstoque, [produto]);

      if (existsEst.length === 0) estCriados++;
      else estJaExistiam++;
    }

    await conn.commit();
  } catch (e) {
    await conn.rollback();
    console.error('❌ Erro durante importação (rollback executado):', e.message);
    await conn.end();
    process.exit(1);
  }

  await conn.end();

  console.log('✅ Importação concluída.');
  console.log(`📄 Arquivo: ${path.basename(filePath)} (aba: ${sheetName})`);
  console.log(`📚 Catálogo -> Inseridos: ${catInseridos} | Atualizados: ${catAtualizados}`);
  console.log(`📦 Estoque  -> Criados: ${estCriados} | Já existiam: ${estJaExistiam}`);
  console.log(`⚠️ Ignorados: ${ignorados}`);
}

main().catch((err) => {
  console.error('❌ Erro fatal:', err);
  process.exit(1);
});