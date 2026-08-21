const wppconnect = require("@wppconnect-team/wppconnect");
const axios = require("axios");

const API_BASE = "http://127.0.0.1:5000";
const api = axios.create({
  baseURL: API_BASE,
  timeout: 15000,
});

const KEYWORDS_PEDIDO = [
  "tela",
  "display",
  "lcd",
  "vidro",
  "bateria",
  "tampa",
  "traseira",
  "carcaca",
  "carcaça",
  "flex",
  "carga",
  "dock",
  "conector",
  "campainha",
  "alto falante",
  "auto falante",
  "alto-falante",
];

const SCORE_CONFIRMAR = 88;
const SCORE_ACEITAR = 75;

// ==========================
// HELPERS
// ==========================
function nowMs() {
  return Date.now();
}

function bestFromId(message) {
  const s = message?.sender?.id?._serialized || message?.sender?.id;
  return String(s || message.from || "").trim();
}

function cleanWid(raw) {
  const digits = String(raw || "")
    .trim()
    .replace(/@c\.us|@lid/gi, "")
    .replace(/\D/g, "");

  if (!digits) return null;

  const full = digits.length === 10 || digits.length === 11 ? "55" + digits : digits;
  return `${full}@c.us`;
}

function isPedidoDePeca(textoLower) {
  if (textoLower.startsWith("tem")) return true;
  return KEYWORDS_PEDIDO.some((k) => textoLower.includes(k));
}

function limparEntrada(textoOriginal) {
  return textoOriginal.replace(/^\s*tem\s+/i, "").trim();
}

function normalizeYesNo(textoLower) {
  const t = textoLower.trim();

  const yes = [
    "sim",
    "s",
    "isso",
    "correto",
    "ok",
    "pode",
    "pode sim",
    "confirmo",
    "confirmar",
    "manda",
    "manda bala",
    "ss",
    "y",
    "yes",
  ];

  const no = ["nao", "não", "nop", "nn", "n", "negativo", "errado", "cancela", "cancelar"];

  if (yes.includes(t)) return "YES";
  if (no.includes(t)) return "NO";
  return null;
}

function textoAjuda() {
  return (
    "Me diga a peça + modelo. Exemplos:\n" +
    "• *tela moto g8 play*\n" +
    "• *bateria a15 5g*\n" +
    "• *flex carga s20*\n" +
    "Se preferir, pode mandar: *tem tela iphone 12?*"
  );
}

function textoMenu() {
  return (
    "📌 *Menu do Bot*\n" +
    "1 - Consultar estoque (digite a peça)\n" +
    "2 - Ver carrinho\n" +
    "3 - Fechar pedidos (enviar carrinho)\n" +
    "4 - Corrigir cadastro (editar item)\n" +
    "5 - Ajuda (exemplos)\n" +
    "6 - Fornecedores (cadastrar/listar)\n" +
    "0 - Menu\n\n" +
    "Dica: você pode digitar *pedidos* ou *fechar pedidos* também."
  );
}

function formatarRespostaResolver(resultado) {
  const status = resultado?.status;

  if (status === "CATALOGO_OK_ESTOQUE") {
    return (
      `✅ *Temos em estoque*\n` +
      `• Produto: ${resultado.produto}\n` +
      `• Categoria: ${resultado.categoria}\n` +
      `• Quantidade disponível: ${resultado.quantidade}\n\n` +
      `Quer dar baixa de *1 unidade* agora? (responda *sim* ou *não*)`
    );
  }

  if (status === "CATALOGO_OK_SEM_ESTOQUE") {
    return (
      `❌ *Sem estoque no momento*\n` +
      `• Produto: ${resultado.produto}\n` +
      `• Categoria: ${resultado.categoria}\n\n` +
      `Quer adicionar ao *carrinho de pedidos*? (responda *sim* ou *não*)`
    );
  }

  if (status === "NAO_CADASTRADO_REGISTRADO") {
    return `⚠️ *Peça não cadastrada no catálogo*\nRegistrei sua solicitação para análise/cotação.\n`;
  }

  return `⚠️ Não consegui processar.\n\n${textoAjuda()}`;
}

function listarEscolhasEdicao(escolhas) {
  const linhas = escolhas.map((it, i) => `${i + 1}) ${it.produto} (${it.categoria || "—"})`);
  return (
    "Encontrei estes itens. Responda com o *número* do item:\n\n" +
    linhas.join("\n") +
    "\n\nDigite *cancelar* para sair."
  );
}

async function textoListaFornecedores(fornecedores) {
  if (!fornecedores?.length) return "Nenhum fornecedor cadastrado.";
  const linhas = fornecedores.map(
    (f, i) => `${i + 1}) ${f.nome} — ${f.whatsapp} ${f.ativo ? "" : "(inativo)"}`
  );
  return "📦 *Fornecedores*\n" + linhas.join("\n");
}

async function resolveBestChatId(client, rawPhoneOrWid) {
  const wid = cleanWid(rawPhoneOrWid);
  if (!wid) throw new Error(`TELEFONE_INVALIDO: ${rawPhoneOrWid}`);

  if (typeof client.checkNumberStatus === "function") {
    const st = await client.checkNumberStatus(wid);
    const serialized = st?.id?._serialized;
    if (serialized && typeof serialized === "string") return serialized;
  }

  return wid;
}

async function debugNumber(client, raw) {
  const wid = cleanWid(raw);

  console.log("[DEBUG] raw:", JSON.stringify(raw));
  console.log("[DEBUG] wid:", JSON.stringify(wid));
  console.log("[DEBUG] wid regex ok?", wid ? /^\d{12,13}@c\.us$/.test(wid) : false);

  if (!wid) return;

  if (typeof client.checkNumberStatus === "function") {
    const st = await client.checkNumberStatus(wid);
    console.log("[DEBUG] checkNumberStatus:", st);
  } else {
    console.log("[DEBUG] checkNumberStatus NÃO existe nessa versão");
  }
}

// ==========================
// SESSÕES USUÁRIO
// ==========================
const sessions = new Map();

function getSession(userId) {
  if (!sessions.has(userId)) {
    sessions.set(userId, {
      lastSeen: 0,
      welcomed: false,

      awaitingConfirm: false,
      pending: null,
      lastRejected: null,

      awaitingActionConfirm: false,
      actionPending: null,

      manualCadastro: {
        active: false,
        step: 0,
        textoOriginal: "",
        marca: "",
        modelo: "",
        categoria: "",
      },

      editProduto: {
        active: false,
        step: 0,
        query: "",
        escolhas: [],
        old: "",
        novo: "",
        categoria: "",
      },

      fornecedores: {
        active: false,
        step: 0,
        nome: "",
      },

      fecharEscolherFornecedor: {
        active: false,
        step: 0,
        lista: [],
      },
    });
  }
  return sessions.get(userId);
}

const WELCOME_TTL_MS = 30 * 60 * 1000;

function shouldWelcome(sess) {
  const idle = nowMs() - (sess.lastSeen || 0);
  return !sess.welcomed || idle > WELCOME_TTL_MS;
}

async function sendTextSafe(client, rawTarget, text) {
  const best = await resolveBestChatId(client, rawTarget);
  console.log(">> sendTextSafe target:", JSON.stringify(best));

  try {
    await client.sendText(best, text);
    return best;
  } catch (e) {
    const msg = String(e?.message || e).toLowerCase();
    console.log(">> sendTextSafe erro:", e);

    if (msg.includes("no lid") && typeof client.getPnLidEntry === "function") {
      const info = await client.getPnLidEntry(best);
      if (info?.lid) {
        const lidTarget = `${info.lid}@lid`;
        console.log(">> sendTextSafe fallback lid:", JSON.stringify(lidTarget));
        await client.sendText(lidTarget, text);
        return lidTarget;
      }
    }

    throw e;
  }
} 

function rejectedRecently(sess, produto) {
  if (!sess?.lastRejected?.produto) return false;
  const within = nowMs() - sess.lastRejected.at < 5 * 60 * 1000;
  return within && sess.lastRejected.produto === produto;
}

// ==========================
// START
// ==========================
wppconnect
  .create({
    session: "tcc-bot",
    catchQR: (base64Qr, asciiQR) => {
      console.log("QR Code gerado, escaneie abaixo:");
      console.log(asciiQR);
    },
    statusFind: (statusSession) => {
      console.log("Status da sessão:", statusSession);
    },

    headless: true,
    useChrome: false,

    browserArgs: [
      "--no-sandbox",
      "--disable-setuid-sandbox",
      "--disable-dev-shm-usage"
    ],
  })
  .then((client) => start(client))
  .catch((error) => console.log("Erro ao iniciar WPP:", error));
  
function start(client) {
  if (typeof client.onStateChange === "function") {
    client.onStateChange((state) => {
      console.log("[STATE CHANGE]", state);

      const badStates = ["CONFLICT", "UNLAUNCHED", "UNPAIRED", "UNPAIRED_IDLE"];
      if (badStates.includes(state)) {
        try {
          client.useHere();
        } catch (e) {
          console.log("Erro ao tentar recuperar sessão:", e);
        }
      }
    });
  }
  client.onMessage(async (message) => {
    try {
      if (!message.body) return;
      if (message.isGroupMsg) return;

      const userId = message.from;
      const bestFrom = bestFromId(message);
      const textoOriginal = message.body.trim();
      const textoLower = textoOriginal.toLowerCase().trim();

      let chatIdIdentificar = bestFrom || userId;
      let telefoneIdentificar = userId || bestFrom;

      if ((chatIdIdentificar || "").endsWith("@lid") && typeof client.getPnLidEntry === "function") {
        try {
          const lidInfo = await client.getPnLidEntry(chatIdIdentificar);
          console.log("[LID DEBUG] lidInfo:", lidInfo);

          const lidSerialized = lidInfo?.lid?._serialized || null;
          const phoneSerialized = lidInfo?.phoneNumber?._serialized || null;

          if (lidSerialized) {
            chatIdIdentificar = lidSerialized;
          }

          if (phoneSerialized) {
            telefoneIdentificar = phoneSerialized;
          }

          console.log("[LID RESOLVIDO]", {
            chatIdIdentificar,
            telefoneIdentificar
          });
        } catch (e) {
          console.log("[LID DEBUG] erro ao resolver LID:", e);
        }
      }
      

      console.log("=================================");
      console.log("[MSG] from:", userId);
      console.log("[MSG] bestFrom:", bestFrom);
      console.log("[MSG] body:", textoOriginal);

      const routeResp = await api.post("/conversas/identificar", {
        chat_id: chatIdIdentificar,
        telefone: telefoneIdentificar,
      });

      const tipoConversa = routeResp.data?.tipo || "USUARIO";
      console.log("[ROTEAMENTO] tipoConversa:", tipoConversa);
      console.log("=================================");

      if (tipoConversa === "FORNECEDOR") {
        console.log("[TRAVA] conversa bloqueada em modo FORNECEDOR");
      }

      // ==========================
      // 2) MODO FORNECEDOR (RETURN SEMPRE)
      // ==========================
      if (tipoConversa === "FORNECEDOR") {
        const txt = textoOriginal.trim();
        const up = txt.toUpperCase();

        // FALAR #123 texto...
        const m = up.match(/^(FALAR|MSG)\s*#\s*(\d+)\s+(.+)$/);
        if (m) {
          const pedidoId = parseInt(m[2], 10);
          const conteudo = txt.replace(/^(FALAR|MSG)\s*#\s*\d+\s+/i, "");

          const info = await api.get("/pedidos_fornecedor/info", {
            params: { id: pedidoId },
          });

          const solicitante = info.data?.solicitante_whatsapp;

          if (!solicitante) {
            await client.sendText(userId, `⚠️ Pedido #${pedidoId} não tem solicitante vinculado.`);
            return;
          }

          await client.sendText(
            solicitante,
            `💬 *Fornecedor (pedido #${pedidoId}):*\n${conteudo}`
          );

          await client.sendText(userId, "✅ Mensagem enviada ao solicitante.");
          return;
        }

        // OK #ID / NAO TEM #ID
        try {
          const messageId =
            message?.id?._serialized ||
            message?.id ||
            null;

          const resp = await api.post("/fornecedor/resposta", {
            chat_id: chatIdIdentificar || bestFrom,
            telefone: telefoneIdentificar || userId,
            texto: textoOriginal,
            message_id: messageId
          });

          const r = resp.data;

          if (r.status === "DUPLICADA") {
            await client.sendText(
              userId,
              "ℹ️ Essa resposta já foi processada antes. Não finalizei nada de novo."
            );
            return;
          }

          if (r.status === "SEM_PENDENCIAS") {
            await client.sendText(
              userId,
              "ℹ️ Não encontrei pedidos pendentes para este fornecedor."
            );
            return;
          }

          if (r.status === "SOMENTE_EXPIRADOS") {
            await client.sendText(
              userId,
              "⏰ Os pedidos pendentes desse fornecedor já expiraram."
            );
            return;
          }

          if (r.status === "IGNORADO") {
            await client.sendText(
              userId,
              "📦 *Modo fornecedor*\n" +
              "Não consegui entender sua resposta.\n\n" +
              "Exemplos aceitos:\n" +
              "• tem todos\n" +
              "• nao tem nenhum\n" +
              "• so tem o #123\n" +
              "• tem todos menos #123\n" +
              "• OK #123\n" +
              "• NAO TEM #123"
            );
            return;
          }

          if (r.status === "ATUALIZADO") {
            for (const solicitante of r.solicitantes || []) {
              const itensConfirmados = (r.atualizados || []).filter(x => x.status === "CONFIRMADO");
              const itensFaltando = (r.atualizados || []).filter(x => x.status === "SEM_ESTOQUE");

              let msg = "📦 *Atualização do fornecedor*\n";

              if (itensConfirmados.length) {
                msg += "\n✅ *Disponíveis:*\n";
                msg += itensConfirmados.map(x => {
                  const estoque = x.estoque;

                  if (estoque) {
                    return `• #${x.id} — ${x.produto} | Estoque: ${estoque.quantidade_antes} → ${estoque.quantidade_depois}`;
                  }

                  return `• #${x.id} — ${x.produto}`;
                }).join("\n");
              }

              if (itensFaltando.length) {
                msg += "\n\n⚠️ *Sem estoque:*\n";
                msg += itensFaltando.map(x => `• #${x.id} — ${x.produto}`).join("\n");
              }

              if (r.expirados?.length) {
                msg += "\n\n⏰ *Expirados (40 min):*\n";
                msg += r.expirados.map(x => `• #${x.id} — ${x.produto}`).join("\n");
              }

              await client.sendText(solicitante, msg);
            }

            let msgFornecedor = `✅ *Resposta processada com sucesso!*\n`;
            msgFornecedor += `• Interpretação: ${r.fonte_parse || "REGRA"}\n`;

            if (r.atualizados?.length) {
              msgFornecedor += "\nItens processados:\n";
              msgFornecedor += r.atualizados.map(x => {
                if (x.estoque) {
                  return `• #${x.id} — ${x.produto} → ${x.status} | Estoque: ${x.estoque.quantidade_antes} → ${x.estoque.quantidade_depois}`;
                }

                return `• #${x.id} — ${x.produto} → ${x.status}`;
              }).join("\n");
            }

            if (r.expirados?.length) {
              msgFornecedor += "\n\nItens expirados:\n";
              msgFornecedor += r.expirados.map(x => `• #${x.id} — ${x.produto}`).join("\n");
            }

            await client.sendText(userId, msgFornecedor);
            return;
          }

          // fallback final
          await client.sendText(
            userId,
            "📦 *Modo fornecedor*\n" +
            "Não consegui entender sua resposta.\n\n" +
            "Exemplos aceitos:\n" +
            "• tem todos\n" +
            "• nao tem nenhum\n" +
            "• so tem o #123\n" +
            "• tem todos menos #123\n" +
            "• OK #123\n" +
            "• NAO TEM #123"
          );

          return;

        } catch (err) {
          console.error("[ERRO FORNECEDOR]", err?.response?.data || err.message || err);

          await client.sendText(
            userId,
            "❌ Ocorreu um erro ao processar sua resposta.\n" +
            "Tente novamente em alguns segundos."
          );

          return;
        }
      }
      // ==========================
      // 3) MODO USUÁRIO NORMAL
      // ==========================
      const sess = getSession(userId);
      sess.lastSeen = nowMs();

      // prioridade: fechar escolhendo fornecedor
      if (sess.fecharEscolherFornecedor?.active) {
        const t = textoOriginal.trim();

        if (["cancelar", "cancela", "sair", "parar"].includes(textoLower)) {
          sess.fecharEscolherFornecedor = { active: false, step: 0, lista: [] };
          await client.sendText(userId, "Fechado ✅ cancelado.\n\n" + textoMenu());
          return;
        }

        if (sess.fecharEscolherFornecedor.step === 1) {
          const n = parseInt(t, 10);
          const lista = sess.fecharEscolherFornecedor.lista || [];

          if (!Number.isFinite(n) || n < 1 || n > lista.length) {
            await client.sendText(userId, "Número inválido 😅\nResponda com o número do fornecedor.");
            return;
          }

          const fornecedor = lista[n - 1];

          const resp = await api.post("/carrinho/fechar_com_fornecedor", {
            fornecedor_id: fornecedor.id,
            solicitante_whatsapp: userId,
          });

          const data = resp.data;

          if (!fornecedor?.whatsapp) {
            await client.sendText(userId, "⚠️ Fornecedor sem telefone cadastrado. Edite/cadastre novamente.");
            sess.fecharEscolherFornecedor = { active: false, step: 0, lista: [] };
            return;
          }

          console.log(">> enviando p/ fornecedor (raw):", JSON.stringify(fornecedor.whatsapp));
          await debugNumber(client, fornecedor.whatsapp);

          const wid = cleanWid(fornecedor.whatsapp);
          console.log(">> enviando p/ fornecedor (wid final):", JSON.stringify(wid));

          if (!wid) {
            await client.sendText(userId, "⚠️ Telefone do fornecedor inválido no cadastro.");
            sess.fecharEscolherFornecedor = { active: false, step: 0, lista: [] };
            return;
          }

          let chatEnviado;
          try {
            chatEnviado = await sendTextSafe(client, fornecedor.whatsapp, data.mensagem_whatsapp);
            console.log(">> chat realmente usado:", JSON.stringify(chatEnviado));
          } catch (e) {
            console.log(">> falha ao enviar para fornecedor:", e);
            await client.sendText(
              userId,
              "⚠️ Não consegui enviar a mensagem ao fornecedor. Verifique a sessão do WhatsApp e tente novamente."
            );
            sess.fecharEscolherFornecedor = { active: false, step: 0, lista: [] };
            return;
          }

          // vincula o chat real do fornecedor no backend
          await api.post("/fornecedor/vincular_chat", {
            fornecedor_id: fornecedor.id,
            chat_id: chatEnviado,
          });

          console.log("[FORNECEDOR VINCULADO]", {
            fornecedor_id: fornecedor.id,
            chat_id: chatEnviado
          });

          sess.fecharEscolherFornecedor = { active: false, step: 0, lista: [] };

          await client.sendText(
            userId,
            `✅ Carrinho enviado!\n` +
              `• Fornecedor: ${fornecedor.nome}\n` +
              `• WhatsApp: ${fornecedor.whatsapp}\n` +
              `• Carrinho: ${data.carrinho_id}\n\n` +
              "Quando o fornecedor responder *OK #ID* ou *NAO TEM #ID*, eu vou te avisar."
          );
          return;
        }
      }

      // fluxo fornecedores
      if (sess.fornecedores?.active) {
        const t = textoOriginal.trim();

        if (["cancelar", "cancela", "sair", "parar"].includes(textoLower)) {
          sess.fornecedores = { active: false, step: 0, nome: "" };
          await client.sendText(userId, "Ok ✅\n\n" + textoMenu());
          return;
        }

        if (sess.fornecedores.step === 1) {
          if (t === "1") {
            const r = await api.get("/fornecedores/listar");
            await client.sendText(userId, await textoListaFornecedores(r.data.fornecedores));
            sess.fornecedores = { active: false, step: 0, nome: "" };
            return;
          }

          if (t === "2") {
            sess.fornecedores.step = 2;
            await client.sendText(userId, "Digite o *nome do fornecedor*:");
            return;
          }

          await client.sendText(userId, "Escolha:\n1) Listar\n2) Cadastrar\n\nDigite *cancelar* para sair.");
          return;
        }

        if (sess.fornecedores.step === 2) {
          sess.fornecedores.nome = t;
          sess.fornecedores.step = 3;
          await client.sendText(
            userId,
            "Agora digite o *telefone/whatsapp do fornecedor*.\nPode ser no formato BR:\nEx: *(11) 9-9999-9999*"
          );
          return;
        }

        if (sess.fornecedores.step === 3) {
          const nome = sess.fornecedores.nome;
          const whatsapp = t;

          const r = await api.post("/fornecedores/criar", { nome, whatsapp });

          sess.fornecedores = { active: false, step: 0, nome: "" };

          await client.sendText(
            userId,
            "✅ Fornecedor cadastrado!\n" +
              `• ID: ${r.data.id}\n` +
              `• Nome: ${r.data.nome}\n` +
              `• WhatsApp (salvo): ${r.data.whatsapp}\n\n` +
              "Digite *3* para fechar pedidos ou *menu*."
          );
          return;
        }
      }

      // fluxo cadastro manual
      if (sess.manualCadastro?.active) {
        const t = textoOriginal.trim();

        if (["cancelar", "cancela", "sair", "parar"].includes(textoLower)) {
          sess.manualCadastro = {
            active: false,
            step: 0,
            textoOriginal: "",
            marca: "",
            modelo: "",
            categoria: "",
          };

          await client.sendText(userId, "Cadastro cancelado ✅\n\n" + textoMenu());
          return;
        }

        if (sess.manualCadastro.step === 1) {
          sess.manualCadastro.marca = t;
          sess.manualCadastro.step = 2;

          await client.sendText(
            userId,
            "2/3) Agora digite o *modelo* do aparelho.\n\nEx: *G8 Play*, *A15 5G*, *iPhone 12*"
          );
          return;
        }

        if (sess.manualCadastro.step === 2) {
          sess.manualCadastro.modelo = t;
          sess.manualCadastro.step = 3;

          await client.sendText(
            userId,
            "3/3) Agora digite a *categoria* da peça:\n\n" +
              "1 - TELAS\n" +
              "2 - BATERIAS\n" +
              "3 - TAMPAS TRASEIRAS\n" +
              "4 - FLEX CARGA\n" +
              "5 - FLEX BOTAO\n" +
              "6 - AUTO FALANTE CAMPAINHA\n" +
              "7 - DOCKS DE CARGA\n" +
              "8 - CONECTORES DE CARGA AVULSO"
          );
          return;
        }

        if (sess.manualCadastro.step === 3) {
          const mapaCategorias = {
            "1": "TELAS",
            "2": "BATERIAS",
            "3": "TAMPAS TRASEIRAS",
            "4": "FLEX CARGA",
            "5": "FLEX BOTAO",
            "6": "AUTO FALANTE CAMPAINHA",
            "7": "DOCKS DE CARGA",
            "8": "CONECTORES DE CARGA AVULSO",
          };

          const categoria = mapaCategorias[t] || t.toUpperCase();

          const resp = await api.post("/cadastrar_manual", {
            texto_original: sess.manualCadastro.textoOriginal,
            marca: sess.manualCadastro.marca,
            modelo: sess.manualCadastro.modelo,
            categoria,
          });

          const r = resp.data;

          sess.manualCadastro = {
            active: false,
            step: 0,
            textoOriginal: "",
            marca: "",
            modelo: "",
            categoria: "",
          };

          await client.sendText(
            userId,
            "✅ *Cadastro realizado com sucesso!*\n\n" +
              `• Produto: ${r.produto_catalogo}\n` +
              `• Marca: ${r.marca}\n` +
              `• Modelo: ${r.modelo}\n` +
              `• Categoria: ${r.categoria}\n\n` +
              "O item foi inserido no catálogo com estoque inicial 0."
          );
          return;
        }
      }

      // boas-vindas
      let welcomedNow = false;
      if (shouldWelcome(sess)) {
        sess.welcomed = true;
        welcomedNow = true;

        await client.sendText(
          userId,
          `👋 Olá! Bem-vindo ao *Sistema de Estoque*.\n` +
            `Eu verifico se a peça está disponível e, se não tiver, crio pedido automático.\n\n` +
            `${textoMenu()}\n\n` +
            `${textoAjuda()}`
        );
      }

      if (
        welcomedNow &&
        !isPedidoDePeca(textoLower) &&
        !["ping", "ajuda", "help", "menu", "0", "1", "2", "3", "4", "5", "6", "pedidos", "fechar pedidos", "editar"].includes(
          textoLower
        )
      ) {
        return;
      }

      // atalhos
      if (textoLower === "menu" || textoLower === "0") {
        await client.sendText(userId, textoMenu());
        return;
      }

      if (textoLower === "5") {
        await client.sendText(userId, textoAjuda());
        return;
      }

      if (textoLower === "6" || textoLower === "fornecedores" || textoLower === "fornecedor") {
        sess.fornecedores = { active: true, step: 1, nome: "" };
        await client.sendText(
          userId,
          "📦 *Fornecedores*\n" +
            "1) Listar fornecedores\n" +
            "2) Cadastrar fornecedor\n\n" +
            "Digite 1 ou 2.\n" +
            "Digite *cancelar* para sair."
        );
        return;
      }

      // confirmação normalizador
      if (sess.awaitingConfirm && sess.pending) {
        const yn = normalizeYesNo(textoLower);

        if (!yn) {
          await client.sendText(userId, "Só pra confirmar: responda *sim* para confirmar ou *não* para corrigir 😊");
          return;
        }

        if (yn === "NO") {
          const rejeitado = sess.pending?.norm?.produto || null;
          if (rejeitado) sess.lastRejected = { produto: rejeitado, at: nowMs() };

          sess.awaitingConfirm = false;
          sess.pending = null;

          await client.sendText(
            userId,
            "Fechado ✅ então *não é esse modelo*.\n\n" +
              "Escreve novamente com mais detalhes (marca + número + versão), por exemplo:\n" +
              "• *tela moto g8 play*\n" +
              "• *tela moto g8 plus*\n" +
              "• *flex carga s20 fe*\n\n" +
              textoAjuda()
          );
          return;
        }

        const { entrada, norm } = sess.pending;

        const resolverPayload = {
          produto: norm.status_normalizacao === "OK" ? norm.produto : null,
          texto_original: entrada,
          categoria_sugerida: norm.categoria || norm.categoria_sugerida || null,
        };

        const resResp = await api.post("/resolver", resolverPayload);
        const resultado = resResp.data;

        sess.awaitingConfirm = false;
        sess.pending = null;

        if (resultado?.status === "CATALOGO_OK_ESTOQUE") {
          sess.awaitingActionConfirm = true;
          sess.actionPending = {
            type: "BAIXA",
            produto: resultado.produto,
            categoria: resultado.categoria,
            texto_original: entrada,
          };
          await client.sendText(userId, formatarRespostaResolver(resultado));
          return;
        }

        if (resultado?.status === "CATALOGO_OK_SEM_ESTOQUE") {
          sess.awaitingActionConfirm = true;
          sess.actionPending = {
            type: "CARRINHO",
            produto: resultado.produto,
            categoria: resultado.categoria,
            texto_original: entrada,
          };
          await client.sendText(userId, formatarRespostaResolver(resultado));
          return;
        }

        if (resultado?.status === "NAO_CADASTRADO_REGISTRADO") {
          sess.manualCadastro.active = true;
          sess.manualCadastro.step = 1;
          sess.manualCadastro.textoOriginal = entrada;

          await client.sendText(
            userId,
            "⚠️ Não encontrei essa peça no catálogo.\n" +
              "Vamos cadastrar rapidinho.\n\n" +
              "1/3) Qual a *marca* do aparelho? (ex: Motorola, Samsung, Xiaomi)\n\n" +
              "_Dica: você pode digitar *cancelar* pra sair._"
          );
          return;
        }

        await client.sendText(userId, formatarRespostaResolver(resultado));
        return;
      }

      // carrinho listar
      if (textoLower === "2" || textoLower === "pedidos") {
        const resp = await api.get("/carrinho/listar", {
          params: { solicitante_chat_id: bestFrom }
        });
        const data = resp.data;

        if (data.status !== "OK" || !data.itens?.length) {
          await client.sendText(userId, "🧾 Carrinho vazio por enquanto.");
          return;
        }

        const linhas = data.itens.map((it, i) => `${i + 1}) ${it.quantidade}x • ${it.produto} (${it.categoria || "—"})`);
        await client.sendText(userId, `🧾 *Carrinho de pedidos* (ID ${data.carrinho_id})\n` + linhas.join("\n"));
        return;
      }

      // iniciar fechar pedidos -> escolher fornecedor
      if (textoLower === "3" || textoLower === "fechar pedidos") {
        sess.fornecedores = { active: false, step: 0, nome: "" };

        const fl = await api.get("/fornecedores/listar");
        const fornecedores = (fl.data?.fornecedores || []).filter((f) => f.ativo);

        if (!fornecedores.length) {
          await client.sendText(
            userId,
            "⚠️ Você ainda não tem fornecedores cadastrados.\nDigite *6* para cadastrar um fornecedor primeiro."
          );
          return;
        }

        sess.fecharEscolherFornecedor = { active: true, step: 1, lista: fornecedores };

        const linhas = fornecedores.map((f, i) => `${i + 1}) ${f.nome} — ${f.whatsapp}`);
        await client.sendText(
          userId,
          "📤 *Fechar pedidos*\n" +
            "Qual fornecedor você quer enviar?\n\n" +
            linhas.join("\n") +
            "\n\nResponda com o *número* ou digite *cancelar*."
        );
        return;
      }

      // editar
      if (textoLower === "4" || textoLower === "editar" || textoLower === "corrigir") {
        sess.editProduto.active = true;
        sess.editProduto.step = 1;
        sess.editProduto.query = "";
        sess.editProduto.escolhas = [];
        sess.editProduto.old = "";
        sess.editProduto.novo = "";
        sess.editProduto.categoria = "";

        await client.sendText(
          userId,
          "🛠️ *Edição de cadastro*\n" +
            "Digite parte do nome do produto para buscar.\n" +
            "Ex: *iphone 99*, *moto g8*, *tela*.\n\n" +
            "Digite *cancelar* para sair."
        );
        return;
      }

      // confirmação de ação
      if (sess.awaitingActionConfirm && sess.actionPending) {
        const yn = normalizeYesNo(textoLower);

        if (!yn) {
          await client.sendText(userId, "Responda *sim* para confirmar ou *não* para cancelar 😊");
          return;
        }

        const p = sess.actionPending;

        if (yn === "NO") {
          sess.awaitingActionConfirm = false;
          sess.actionPending = null;
          await client.sendText(userId, "Beleza ✅ não vou fazer nada.");
          return;
        }

        if (p.type === "BAIXA") {
          const resp = await api.post("/estoque/baixar_confirmado", { produto: p.produto });
          const r = resp.data;

          sess.awaitingActionConfirm = false;
          sess.actionPending = null;

          await client.sendText(
            userId,
            `✅ *Baixa realizada*\n• Produto: ${r.produto}\n• Quantidade: ${r.quantidade_antes} → ${r.quantidade_depois}`
          );
          return;
        }

        if (p.type === "CARRINHO") {
          const resp = await api.post("/carrinho/adicionar", {
            produto: p.produto,
            categoria: p.categoria || null,
            quantidade: 1,
            solicitante_chat_id: bestFrom,
          });

          sess.awaitingActionConfirm = false;
          sess.actionPending = null;

          await client.sendText(
            userId,
            `🧾 *Adicionado ao carrinho*\n` +
              `• Produto: ${resp.data.produto}\n` +
              `• Quantidade: ${resp.data.quantidade}\n\n` +
              `Digite *2* para ver o carrinho ou *3* para enviar ao fornecedor.`
          );
          return;
        }

        sess.awaitingActionConfirm = false;
        sess.actionPending = null;
        await client.sendText(userId, "Ops, não reconheci a ação pendente 😅");
        return;
      }

      // ajuda/ping
      if (textoLower === "ajuda" || textoLower === "help") {
        await client.sendText(userId, textoAjuda());
        return;
      }

      if (textoLower === "ping") {
        await client.sendText(userId, "🏓 Pong! Bot online.");
        return;
      }

      if (textoLower === "1") {
        await client.sendText(userId, "🔎 Beleza! Agora digite a *peça + modelo*.\n\n" + textoAjuda());
        return;
      }

      if (!isPedidoDePeca(textoLower)) {
        await client.sendText(
          userId,
          "Não entendi certinho 😅\nVocê quer consultar alguma peça?\n\n" + textoMenu() + "\n\n" + textoAjuda()
        );
        return;
      }

      const entrada = limparEntrada(textoOriginal);
      if (!entrada) {
        await client.sendText(userId, "Me diga a peça que você precisa.\n\n" + textoAjuda());
        return;
      }

      let normResp;
      try {
        normResp = await api.post("/normalizar", { mensagem: entrada });
      } catch (e) {
        normResp = await api.post("/normalizar", { mensagem: entrada });
      }

      const norm = normResp.data;

      if (norm.status_normalizacao !== "OK" || (typeof norm.score === "number" && norm.score < SCORE_ACEITAR)) {
        await api.post("/resolver", {
          produto: null,
          texto_original: entrada,
          categoria_sugerida: norm.categoria_sugerida || norm.categoria || null,
        });

        sess.manualCadastro.active = true;
        sess.manualCadastro.step = 1;
        sess.manualCadastro.textoOriginal = entrada;

        await client.sendText(
          userId,
          "⚠️ Não encontrei essa peça no catálogo.\n" +
            "Vamos cadastrar rapidinho.\n\n" +
            "1/3) Qual a *marca* do aparelho? (ex: Motorola, Samsung, Xiaomi)\n\n" +
            "_Dica: você pode digitar *cancelar* pra sair._"
        );
        return;
      }

      if (typeof norm.score === "number" && norm.score < SCORE_CONFIRMAR) {
        if (rejectedRecently(sess, norm.produto)) {
          await client.sendText(
            userId,
            "Eu vi que você já disse que *não é* esse modelo 😊\n\n" +
              "Manda de novo incluindo a versão certinha (play/pro/plus/fe/etc).\n\n" +
              textoAjuda()
          );
          return;
        }

        sess.awaitingConfirm = true;
        sess.pending = { entrada, norm };

        await client.sendText(
          userId,
          `Encontrei algo parecido:\n• *${norm.produto}*\n• Categoria: ${norm.categoria}\n• Score: ${Number(norm.score).toFixed(
            1
          )}\n\nVocê confirma que é isso mesmo? (responda *sim* ou *não*)`
        );
        return;
      }

      const resResp = await api.post("/resolver", {
        produto: norm.produto,
        texto_original: entrada,
        categoria_sugerida: norm.categoria || null,
      });
      const resultado = resResp.data;

      if (resultado?.status === "CATALOGO_OK_ESTOQUE") {
        sess.awaitingActionConfirm = true;
        sess.actionPending = {
          type: "BAIXA",
          produto: resultado.produto,
          categoria: resultado.categoria,
          texto_original: entrada,
        };
        await client.sendText(userId, formatarRespostaResolver(resultado));
        return;
      }

      if (resultado?.status === "CATALOGO_OK_SEM_ESTOQUE") {
        sess.awaitingActionConfirm = true;
        sess.actionPending = {
          type: "CARRINHO",
          produto: resultado.produto,
          categoria: resultado.categoria,
          texto_original: entrada,
        };
        await client.sendText(userId, formatarRespostaResolver(resultado));
        return;
      }

      if (resultado?.status === "NAO_CADASTRADO_REGISTRADO") {
        sess.manualCadastro.active = true;
        sess.manualCadastro.step = 1;
        sess.manualCadastro.textoOriginal = entrada;

        await client.sendText(
          userId,
          "⚠️ Não encontrei essa peça no catálogo.\n" +
            "Vamos cadastrar rapidinho.\n\n" +
            "1/3) Qual a *marca* do aparelho? (ex: Motorola, Samsung, Xiaomi)\n\n" +
            "_Dica: você pode digitar *cancelar* pra sair._"
        );
        return;
      }

      await client.sendText(userId, formatarRespostaResolver(resultado));
      return;
    } catch (error) {
      const status = error?.response?.status;
      const data = error?.response?.data;

      console.error("Erro:", status, data || error.message);

      if (status === 404) {
        await apiSafeSend(message.from, "❌ Endpoint não encontrado (404). Verifique se a API Flask está atualizada e rodando.");
        return;
      }

      if (status) {
        await apiSafeSend(
          message.from,
          `❌ Erro na API (${status}).\nDetalhes: ${data?.erro || JSON.stringify(data) || "sem detalhes"}`
        );
        return;
      }

      await apiSafeSend(
        message.from,
        "❌ Ops! Falha ao consultar o sistema.\nVerifique se a API Flask está rodando na porta 5000."
      );
    }
  });

  async function apiSafeSend(to, text) {
    try {
      await client.sendText(to, text);
    } catch (e) {
      console.error("[sendText] falhou:", e?.message || e);
    }
  }
}