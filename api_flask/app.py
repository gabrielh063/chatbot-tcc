from flask import Flask, request, jsonify
import pymysql
from flask_cors import CORS
from rapidfuzz import process, fuzz
import ollama
import re
import unicodedata
import json
import time
from datetime import datetime, timedelta

NORMALIZE_CACHE = {}
CACHE_MAX = 500  # quantidade de frases

def invalidate_catalog_cache():
    # força recarregar catálogo no próximo /normalizar
    CAT_CACHE["loaded_at"] = 0
    CAT_CACHE["catalogo"] = []
    CAT_CACHE["cat_norm"] = []
    CAT_CACHE["nomes_norm"] = []

    # limpa cache de normalização (evita “não encontrado” ficar preso)
    NORMALIZE_CACHE.clear()

CAT_CACHE = {
    "loaded_at": 0,
    "catalogo": [],
    "cat_norm": [],
    "nomes_norm": [],
}
CAT_TTL = 60  # recarrega do banco a cada 60s (ajuste)

app = Flask(__name__)
CORS(app)

VERSOES = {
    "pro", "plus", "ultra", "max", "mini", "lite", "se", "prime", "play",
    "neo", "power", "fe", "edge"
}

def get_best_digits(s: str) -> str:
    s = (s or "").strip()
    s = re.sub(r"@c\.us|@lid", "", s, flags=re.I)
    digits = re.sub(r"\D", "", s)

    if not digits:
        return ""

    if len(digits) in (10, 11):
        digits = "55" + digits

    return digits

def registrar_mensagem_processada(cursor, message_id: str, chat_id: str, fornecedor_id=None, payload_texto=None):
    """
    Retorna:
      True  -> mensagem registrada agora
      False -> mensagem já existia
    """
    if not message_id:
        # se não veio message_id, não quebra o fluxo
        return True

    try:
        cursor.execute(
            """
            INSERT INTO mensagens_processadas
            (message_id, chat_id, fornecedor_id, payload_texto)
            VALUES (%s, %s, %s, %s)
            """,
            (message_id, chat_id, fornecedor_id, payload_texto)
        )
        return True
    except pymysql.err.IntegrityError:
        return False


def upsert_conversa(cursor, chat_id: str, telefone_digits: str = "", tipo: str = "USUARIO", estado: str = "LIVRE", contexto=None):
    contexto_json = json.dumps(contexto or {}, ensure_ascii=False)

    cursor.execute("SELECT id FROM conversas WHERE chat_id=%s LIMIT 1", (chat_id,))
    row = cursor.fetchone()

    if row:
        cursor.execute(
            """
            UPDATE conversas
            SET telefone_digits=%s, tipo=%s, estado=%s, contexto_json=%s, ativo=1
            WHERE chat_id=%s
            """,
            (telefone_digits or None, tipo, estado, contexto_json, chat_id)
        )
        return row["id"]

    cursor.execute(
        """
        INSERT INTO conversas (chat_id, telefone_digits, tipo, estado, contexto_json, ativo)
        VALUES (%s, %s, %s, %s, %s, 1)
        """,
        (chat_id, telefone_digits or None, tipo, estado, contexto_json)
    )
    return cursor.lastrowid

def normalize_phone_digits_br(s: str) -> str:
    s = (s or "").strip()
    # pega só dígitos
    digits = re.sub(r"\D", "", s)

    # se veio com 0, remove
    if digits.startswith("0"):
        digits = digits.lstrip("0")

    # se veio sem DDI, assume BR (55)
    if len(digits) in (10, 11):  # DDD+numero
        digits = "55" + digits

    return digits

def phone_to_wid(s: str) -> str:
    digits = normalize_phone_digits_br(s)
    if not digits:
        return ""
    return f"{digits}@c.us"

def get_or_create_carrinho(cursor, solicitante_chat_id: str):
    solicitante_chat_id = (solicitante_chat_id or "").strip()
    if not solicitante_chat_id:
        raise ValueError("solicitante_chat_id é obrigatório")

    cursor.execute(
        """
        SELECT id
        FROM pedidos_carrinho
        WHERE status='ABERTO' AND solicitante_chat_id=%s
        ORDER BY id DESC
        LIMIT 1
        """,
        (solicitante_chat_id,)
    )
    c = cursor.fetchone()
    if c:
        return c["id"]

    cursor.execute(
        """
        INSERT INTO pedidos_carrinho (status, solicitante_chat_id)
        VALUES ('ABERTO', %s)
        """,
        (solicitante_chat_id,)
    )
    return cursor.lastrowid

def extrair_tokens_obrigatorios(texto: str):
    """
    Retorna tokens que devem existir no produto do catálogo:
    - marca (canonizada)
    - números e alfanuméricos (g8, a15, 9a, 12, s20, etc)
    - versões (play, pro, fe, etc)
    """
    t = normalize_query(texto)

    marca = extrair_marca(texto)  # canonical
    v_user = extrair_versoes(texto)
    u_nums, u_alnum = extrair_numeros_modelo(texto)

    obrig = set()
    if marca:
        obrig.add(marca)

    obrig |= set(v_user)
    obrig |= set(u_nums)
    obrig |= set(u_alnum)

    return obrig, marca

def get_catalog_cached(cursor):
    now = time.time()
    if (now - CAT_CACHE["loaded_at"]) < CAT_TTL and CAT_CACHE["catalogo"]:
        return CAT_CACHE["catalogo"], CAT_CACHE["cat_norm"], CAT_CACHE["nomes_norm"]

    cursor.execute("SELECT produto, categoria, preco_custo FROM catalogo_produtos")
    catalogo = cursor.fetchall()

    cat_norm = []
    for item in catalogo:
        original = item["produto"]
        norm = normalize_query(original)
        cat_norm.append((norm, original))

    nomes_norm = [x[0] for x in cat_norm]

    CAT_CACHE["loaded_at"] = now
    CAT_CACHE["catalogo"] = catalogo
    CAT_CACHE["cat_norm"] = cat_norm
    CAT_CACHE["nomes_norm"] = nomes_norm

    return catalogo, cat_norm, nomes_norm

def extrair_versoes(texto: str):
    t = normalize_query(texto)
    return set(t.split()) & VERSOES

def versao_compativel(texto_usuario: str, produto_catalogo: str) -> bool:
    v_user = extrair_versoes(texto_usuario)
    v_prod = extrair_versoes(produto_catalogo)

    # Caso 1: usuário especificou versão -> produto TEM que ter alguma das versões
    if v_user:
        return bool(v_user & v_prod)

    # Caso 2: usuário NÃO especificou versão -> produto NÃO pode ter versão
    # (evita "S20" virar "S20 FE")
    if v_prod:
        return False

    return True


def extrair_numeros_modelo(texto: str):
    """
    Extrai:
    - números (ex: 12, 15, 54, 1020) inclusive colados em palavras (iphone12, g54, a15)
    - padrões alfanuméricos comuns (9a, 10s, a15, g54)
    """
    t = normalize_query(texto)

    # 1) números em qualquer lugar (inclusive colados em letras)
    nums = set(re.findall(r"\d{1,4}", t))  # até 4 dígitos pra pegar 1020 etc

    # 2) tokens alfanuméricos tipo: 9a, 10s, a15, g54, iphone12
    # pega sequências letra+numero ou numero+letra (bem genérico)
    alnum = set(re.findall(r"\b[a-z]+\d{1,4}\b|\b\d{1,4}[a-z]+\b", t))

    return nums, alnum


def modelos_compativeis(texto_usuario: str, produto_catalogo: str):
    u_nums, u_alnum = extrair_numeros_modelo(texto_usuario)
    p_nums, p_alnum = extrair_numeros_modelo(produto_catalogo)

    # Se o usuário informou números (12, 15, 54...) o produto precisa compartilhar ao menos 1
    if u_nums:
        if not (u_nums & p_nums):
            return False

    # Se usuário informou padrão alfanumérico (9a, g54, a15, iphone12), precisa bater também
    if u_alnum:
        if not (u_alnum & p_alnum):
            return False

    return True


BRAND_SYNONYMS = {
    "motorola": {"motorola", "moto"},
    "samsung": {"samsung"},
    "xiaomi": {"xiaomi", "redmi", "poco"},
    "apple": {"iphone", "apple"},
    "realme": {"realme"},
    "oppo": {"oppo"},
    "vivo": {"vivo"},
    "infinix": {"infinix"},
    "tecno": {"tecno"},
    "nokia": {"nokia"},
    "lg": {"lg"},
    "asus": {"asus"},
}

def extrair_marca(texto: str):
    t = normalize_query(texto)
    tokens = set(t.split())
    for canonical, syns in BRAND_SYNONYMS.items():
        if tokens & syns:
            return canonical
    return None

def filtrar_por_marca(nomes_norm, cat_norm, marca_canonica):
    if not marca_canonica:
        return nomes_norm, cat_norm

    syns = BRAND_SYNONYMS.get(marca_canonica, {marca_canonica})
    filtrado = [(norm, orig) for (norm, orig) in cat_norm if set(norm.split()) & syns]

    if filtrado:
        return [x[0] for x in filtrado], filtrado

    return nomes_norm, cat_norm

STOPWORDS = {
    "tem",
    "temos",
    "vc",
    "vcs",
    "você",
    "vocês",
    "ai",
    "aí",
    "por",
    "favor",
    "pra",
    "para",
    "do",
    "da",
    "de",
    "um",
    "uma",
    "o",
    "a",
    "os",
    "as",
    "no",
    "na",
    "nos",
    "nas",
    "e",
    "com",
    "dessa",
    "desse",
    "esse",
    "essa",
}


def strip_accents(text: str) -> str:
    text = unicodedata.normalize("NFKD", text)
    return "".join([c for c in text if not unicodedata.combining(c)])


def normalize_query(text: str) -> str:
    text = (text or "").lower().strip()
    text = strip_accents(text)
    text = re.sub(r"([a-z]+)(\d+)", r"\1 \2", text)
    text = re.sub(r"(\d+)([a-z]+)", r"\1 \2", text)
    text = re.sub(r"[^\w\s]", " ", text)  
    text = re.sub(r"\s+", " ", text).strip()
    tokens = [t for t in text.split() if t not in STOPWORDS]
    return " ".join(tokens)

# ===== DETECÇÃO RÁPIDA DE CATEGORIA (EVITA CHAMAR IA) =====
CATEGORY_KEYWORDS = {
    "TELAS": ["tela", "display", "lcd", "frontal", "vidro"],
    "BATERIAS": ["bateria"],
    "TAMPAS TRASEIRAS": ["tampa", "traseira", "carcaca", "carcaça"],
    "FLEX CARGA": ["flex carga", "flat carga"],
    "FLEX BOTAO": [
        "flex botao",
        "flex botão",
        "botao power",
        "botão power",
        "botao volume",
        "botão volume",
    ],
    "AUTO FALANTE CAMPAINHA": [
        "campainha",
        "alto falante",
        "auto falante",
        "alto-falante",
    ],
    "DOCKS DE CARGA": ["dock", "placa de carga"],
    "CONECTORES DE CARGA AVULSO": ["conector", "usb", "type c", "type-c", "lightning"],
}

def registrar_mensagem_processada(cursor, message_id: str, chat_id: str, fornecedor_id=None, payload_texto=None):
    if not message_id:
        return True

    try:
        cursor.execute(
            """
            INSERT INTO mensagens_processadas
            (message_id, chat_id, fornecedor_id, payload_texto)
            VALUES (%s, %s, %s, %s)
            """,
            (message_id, chat_id, fornecedor_id, payload_texto)
        )
        return True
    except pymysql.err.IntegrityError:
        return False
    
FORNECEDOR_TIMEOUT_MIN = 40

def is_pedido_expirado(created_at):
    if not created_at:
        return False
    return datetime.now() - created_at > timedelta(minutes=FORNECEDOR_TIMEOUT_MIN)  

def normalize_supplier_text(texto: str) -> str:
    txt = strip_accents(texto or "").lower().strip()
    txt = re.sub(r"\s+", " ", txt)
    return txt

def parse_ids_from_text(texto: str):
    t = normalize_supplier_text(texto)

    ids_hash = re.findall(r"#\s*(\d+)", t)
    if ids_hash:
        return list(dict.fromkeys(int(x) for x in ids_hash))

    ids_plain = re.findall(r"\b(\d{1,10})\b", t)
    return list(dict.fromkeys(int(x) for x in ids_plain))

def parse_fornecedor_resposta_padronizada(texto: str, pedidos_abertos: list):
    """
    Retorna dict:
    {
      "intent": "ALL_AVAILABLE" | "ALL_UNAVAILABLE" | "ONLY_AVAILABLE" | "ALL_EXCEPT_UNAVAILABLE" | "EXPLICIT_AVAILABLE" | "EXPLICIT_UNAVAILABLE" | None,
      "ids_available": [...],
      "ids_unavailable": [...],
      "raw": texto_original
    }
    """
    txt = normalize_supplier_text(texto)
    ids_texto = parse_ids_from_text(txt)
    ids_abertos = [int(p["id"]) for p in pedidos_abertos]

    # 1) Se só há um pedido aberto, aceitar "tem" / "nao tem"
    if len(ids_abertos) == 1:
        pid = ids_abertos[0]

        positivos_single = ["tem", "tenho", "ok", "disponivel", "possuo", "sim"]
        negativos_single = ["nao tem", "não tem", "sem estoque", "indisponivel", "nao possuo", "não possuo", "nao", "não"]

        if txt in [strip_accents(x).lower() for x in positivos_single]:
            return {
                "intent": "EXPLICIT_AVAILABLE",
                "ids_available": [pid],
                "ids_unavailable": [],
                "raw": texto
            }

        if txt in [strip_accents(x).lower() for x in negativos_single]:
            return {
                "intent": "EXPLICIT_UNAVAILABLE",
                "ids_available": [],
                "ids_unavailable": [pid],
                "raw": texto
            }

    # 2) "nao tem nenhum"
    if "nao tem nenhum" in txt or "não tem nenhum" in txt or "nenhum disponivel" in txt or "nenhum disponível" in txt:
        return {
            "intent": "ALL_UNAVAILABLE",
            "ids_available": [],
            "ids_unavailable": ids_abertos,
            "raw": texto
        }

    # 3) "tem todos"
    if "tem todos" in txt or "todos disponiveis" in txt or "todos disponíveis" in txt:
        if "menos" not in txt:
            return {
                "intent": "ALL_AVAILABLE",
                "ids_available": ids_abertos,
                "ids_unavailable": [],
                "raw": texto
            }

    # 4) "tem todos menos #id"
    if ("tem todos menos" in txt or "todos menos" in txt) and ids_texto:
        ids_unavailable = [pid for pid in ids_texto if pid in ids_abertos]
        ids_available = [pid for pid in ids_abertos if pid not in ids_unavailable]
        return {
            "intent": "ALL_EXCEPT_UNAVAILABLE",
            "ids_available": ids_available,
            "ids_unavailable": ids_unavailable,
            "raw": texto
        }

    # 5) "so tem o #id"
    if ("so tem" in txt or "só tem" in txt or "apenas tem" in txt) and ids_texto:
        ids_available = [pid for pid in ids_texto if pid in ids_abertos]
        ids_unavailable = [pid for pid in ids_abertos if pid not in ids_available]
        return {
            "intent": "ONLY_AVAILABLE",
            "ids_available": ids_available,
            "ids_unavailable": ids_unavailable,
            "raw": texto
        }

    # 6) explícito por IDs
    positivos = ["ok", "tenho", "tem", "disponivel", "disponível", "possuo", "confirmado"]
    negativos = ["nao tem", "não tem", "sem estoque", "indisponivel", "indisponível", "nao possuo", "não possuo"]

    if ids_texto:
        if any(strip_accents(p).lower() in txt for p in positivos):
            ids_available = [pid for pid in ids_texto if pid in ids_abertos]
            return {
                "intent": "EXPLICIT_AVAILABLE",
                "ids_available": ids_available,
                "ids_unavailable": [],
                "raw": texto
            }

        if any(strip_accents(n).lower() in txt for n in negativos):
            ids_unavailable = [pid for pid in ids_texto if pid in ids_abertos]
            return {
                "intent": "EXPLICIT_UNAVAILABLE",
                "ids_available": [],
                "ids_unavailable": ids_unavailable,
                "raw": texto
            }

    return {
        "intent": None,
        "ids_available": [],
        "ids_unavailable": [],
        "raw": texto
    }
    
def parse_fornecedor_resposta_com_ia(texto: str, pedidos_abertos: list):
    """
    Retorno esperado:
    {
      "intent": "ALL_AVAILABLE" | "ALL_UNAVAILABLE" | "ONLY_AVAILABLE" | "ALL_EXCEPT_UNAVAILABLE" | "EXPLICIT_AVAILABLE" | "EXPLICIT_UNAVAILABLE" | "UNKNOWN",
      "ids_available": [1,2],
      "ids_unavailable": [3],
      "confidence": "HIGH" | "LOW"
    }
    """
    ids_abertos = [int(p["id"]) for p in pedidos_abertos]

    prompt = f"""
Você é um parser de respostas de fornecedor para WhatsApp.
Responda SOMENTE JSON válido.

Pedidos abertos: {ids_abertos}

Mensagem do fornecedor:
\"\"\"{texto}\"\"\"

Interprete a intenção usando apenas estes tipos:
- ALL_AVAILABLE
- ALL_UNAVAILABLE
- ONLY_AVAILABLE
- ALL_EXCEPT_UNAVAILABLE
- EXPLICIT_AVAILABLE
- EXPLICIT_UNAVAILABLE
- UNKNOWN

Regras:
- ids_available e ids_unavailable devem conter apenas IDs presentes em {ids_abertos}
- se não tiver certeza, use UNKNOWN e confidence LOW
- se a frase indicar que tem todos menos alguns IDs, coloque os faltantes em ids_unavailable
- se a frase indicar que só tem alguns IDs, coloque esses em ids_available e o resto não precisa ser expandido
- se houver apenas um pedido aberto e a mensagem for “tem”, classifique como EXPLICIT_AVAILABLE desse único ID
- se houver apenas um pedido aberto e a mensagem for “nao tem”, classifique como EXPLICIT_UNAVAILABLE desse único ID

Formato obrigatório:
{{
  "intent": "...",
  "ids_available": [],
  "ids_unavailable": [],
  "confidence": "HIGH"
}}
"""

    try:
        resp = ollama.chat(
            model="llama3:8b",
            messages=[{"role": "user", "content": prompt}],
            options={"temperature": 0}
        )
        content = resp["message"]["content"].strip()
        parsed = json.loads(content)

        intent = parsed.get("intent")
        ids_available = [int(x) for x in parsed.get("ids_available", []) if int(x) in ids_abertos]
        ids_unavailable = [int(x) for x in parsed.get("ids_unavailable", []) if int(x) in ids_abertos]
        confidence = parsed.get("confidence", "LOW")

        return {
            "intent": intent,
            "ids_available": ids_available,
            "ids_unavailable": ids_unavailable,
            "confidence": confidence
        }
    except Exception:
        return {
            "intent": "UNKNOWN",
            "ids_available": [],
            "ids_unavailable": [],
            "confidence": "LOW"
        }
        
        
def resolver_mapa_final_resposta(parsed: dict, pedidos_abertos: list):
    ids_abertos = [int(p["id"]) for p in pedidos_abertos]

    ids_available = set(parsed.get("ids_available", []))
    ids_unavailable = set(parsed.get("ids_unavailable", []))
    intent = parsed.get("intent")

    if intent == "ALL_AVAILABLE":
        ids_available = set(ids_abertos)
        ids_unavailable = set()

    elif intent == "ALL_UNAVAILABLE":
        ids_available = set()
        ids_unavailable = set(ids_abertos)

    elif intent == "ONLY_AVAILABLE":
        ids_available = ids_available & set(ids_abertos)
        ids_unavailable = set(ids_abertos) - ids_available

    elif intent == "ALL_EXCEPT_UNAVAILABLE":
        ids_unavailable = ids_unavailable & set(ids_abertos)
        ids_available = set(ids_abertos) - ids_unavailable

    elif intent == "EXPLICIT_AVAILABLE":
        ids_available = ids_available & set(ids_abertos)

    elif intent == "EXPLICIT_UNAVAILABLE":
        ids_unavailable = ids_unavailable & set(ids_abertos)

    return {
        "ids_available": sorted(ids_available),
        "ids_unavailable": sorted(ids_unavailable)
    }

def detectar_categoria_por_keywords(texto: str):
    t = (texto)
    for categoria, palavras in CATEGORY_KEYWORDS.items():
        for p in palavras:
            if p in t:
                return categoria
    return None


def cache_get(key: str):
    return NORMALIZE_CACHE.get(key)


def cache_set(key: str, value: dict):
    NORMALIZE_CACHE[key] = value
    if len(NORMALIZE_CACHE) > CACHE_MAX:
        # remove o primeiro item inserido (FIFO simples)
        NORMALIZE_CACHE.pop(next(iter(NORMALIZE_CACHE)))


# CONFIGURAÇÃO DO BANCO
def get_connection():
    return pymysql.connect(
        host="127.0.0.1",
        user="root",
        password="root",
        database="estoque",
        cursorclass=pymysql.cursors.DictCursor,
    )


# 🔎 VERIFICAR ESTOQUE
@app.route("/estoque", methods=["GET"])
def verificar_estoque():
    produto = request.args.get("produto")

    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("SELECT * FROM estoque_fisico WHERE produto = %s", (produto,))
    resultado = cursor.fetchone()

    conn.close()

    if resultado:
        return jsonify({"existe": True, "quantidade": resultado["quantidade"]})
    else:
        return jsonify({"existe": False, "quantidade": 0})


# 📉 DAR BAIXA NO ESTOQUE
@app.route("/estoque/baixar", methods=["POST"])
def baixar_estoque():
    data = request.json
    produto = data.get("produto")

    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute(
        "SELECT quantidade FROM estoque_fisico WHERE produto = %s", (produto,)
    )
    resultado = cursor.fetchone()

    if resultado and resultado["quantidade"] > 0:
        nova_qtd = resultado["quantidade"] - 1
        cursor.execute(
            "UPDATE estoque_fisico SET quantidade = %s WHERE produto = %s",
            (nova_qtd, produto),
        )
        conn.commit()
        conn.close()

        return jsonify({"status": "baixado", "nova_quantidade": nova_qtd})

    conn.close()
    return jsonify({"status": "sem_estoque"}), 400

@app.route("/estoque/baixar_confirmado", methods=["POST"])
def baixar_confirmado():
    data = request.json or {}
    produto = (data.get("produto") or "").strip()

    if not produto:
        return jsonify({"erro": "produto é obrigatório"}), 400

    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT quantidade FROM estoque_fisico WHERE produto=%s LIMIT 1", (produto,))
        est = cursor.fetchone()
        qtd = est["quantidade"] if est else 0

        if qtd <= 0:
            return jsonify({"status":"SEM_ESTOQUE", "produto":produto}), 400

        nova = qtd - 1
        cursor.execute("UPDATE estoque_fisico SET quantidade=%s WHERE produto=%s", (nova, produto))
        conn.commit()
        return jsonify({"status":"BAIXA_OK", "produto":produto, "quantidade_antes":qtd, "quantidade_depois":nova})
    except Exception as e:
        conn.rollback()
        return jsonify({"erro": str(e)}), 500
    finally:
        conn.close()

# 📦 CRIAR PEDIDO AO FORNECEDOR
@app.route("/pedido", methods=["POST"])
def criar_pedido():
    data = request.json
    produto = data.get("produto")

    print("Recebendo pedido:", produto)

    conn = get_connection()
    cursor = conn.cursor()

    cursor.execute("INSERT INTO pedidos_fornecedor (produto) VALUES (%s)", (produto,))

    conn.commit()
    conn.close()

    return jsonify({"status": "pedido_criado"})


@app.route("/resolver", methods=["POST"])
def resolver():
    """
    Resolver SEM side effects (não dá baixa, não cria pedido).
    Entrada:
      {
        "produto": "Tela Apple iPhone 99" (pode ser null),
        "texto_original": "tem tela iphone 99",
        "categoria_sugerida": "TELAS" (opcional)
      }

    Saída:
      - NAO_CADASTRADO_REGISTRADO
      - CATALOGO_OK_ESTOQUE (retorna quantidade)
      - CATALOGO_OK_SEM_ESTOQUE (retorna quantidade=0)
    """
    data = request.json or {}
    produto = (data.get("produto") or "").strip()
    texto_original = (data.get("texto_original") or "").strip()
    categoria_sugerida = (data.get("categoria_sugerida") or "").strip().upper() or None

    if not texto_original:
        return jsonify({"erro": "texto_original é obrigatório"}), 400

    conn = get_connection()
    cursor = conn.cursor()

    try:
        # ✅ Se não veio produto normalizado, registra como não cadastrado
        if not produto:
            cursor.execute(
                """
                INSERT INTO solicitacoes_nao_cadastradas (texto_original, produto_sugerido, categoria_sugerida)
                VALUES (%s, %s, %s)
                """,
                (texto_original, None, categoria_sugerida),
            )
            conn.commit()
            return jsonify(
                {
                    "status": "NAO_CADASTRADO_REGISTRADO",
                    "mensagem": "Não identifiquei a peça no catálogo. Registrei para análise/cotação.",
                    "produto_sugerido": None,
                    "categoria_sugerida": categoria_sugerida,
                }
            )

        # 1) Verifica se existe no catálogo
        cursor.execute(
            "SELECT produto, categoria, preco_custo FROM catalogo_produtos WHERE produto = %s LIMIT 1",
            (produto,),
        )
        cat = cursor.fetchone()

        # ✅ Se não existe no catálogo, registra solicitação com sugestão
        if not cat:
            cursor.execute(
                """
                INSERT INTO solicitacoes_nao_cadastradas (texto_original, produto_sugerido, categoria_sugerida)
                VALUES (%s, %s, %s)
                """,
                (texto_original, produto, categoria_sugerida),
            )
            conn.commit()
            return jsonify(
                {
                    "status": "NAO_CADASTRADO_REGISTRADO",
                    "mensagem": "Não encontrei essa peça no catálogo. Registrei para análise/cotação.",
                    "produto_sugerido": produto,
                    "categoria_sugerida": categoria_sugerida,
                }
            )

        # 2) Existe no catálogo: consulta estoque (SEM atualizar nada)
        cursor.execute(
            "SELECT quantidade FROM estoque_fisico WHERE produto = %s LIMIT 1",
            (cat["produto"],),
        )
        est = cursor.fetchone()
        quantidade = int(est["quantidade"]) if est and est.get("quantidade") is not None else 0

        preco_custo = None
        try:
            preco_custo = float(cat["preco_custo"]) if cat.get("preco_custo") is not None else None
        except:
            preco_custo = None

        if quantidade > 0:
            return jsonify(
                {
                    "status": "CATALOGO_OK_ESTOQUE",
                    "produto": cat["produto"],
                    "categoria": cat["categoria"],
                    "preco_custo": preco_custo,
                    "quantidade": quantidade,
                    "acao_sugerida": "CONFIRMAR_BAIXA",
                    "mensagem": "Tem em estoque. Confirme se deseja dar baixa de 1 unidade.",
                }
            )

        return jsonify(
            {
                "status": "CATALOGO_OK_SEM_ESTOQUE",
                "produto": cat["produto"],
                "categoria": cat["categoria"],
                "preco_custo": preco_custo,
                "quantidade": 0,
                "acao_sugerida": "ADICIONAR_CARRINHO",
                "mensagem": "Sem estoque. Sugiro adicionar ao carrinho de pedidos.",
            }
        )

    except Exception as e:
        conn.rollback()
        return jsonify({"erro": str(e)}), 500
    finally:
        conn.close()

@app.route("/normalizar", methods=["POST"])
def normalizar():
    data = request.json or {}
    mensagem = (data.get("mensagem") or "").strip()

    if not mensagem:
        return jsonify({"erro": "mensagem é obrigatória"}), 400

    # CACHE
    cache_key = normalize_query(mensagem)
    cached = cache_get(cache_key)
    if cached:
        if isinstance(cached, dict):
            resp_cached = cached.copy()
            resp_cached["cache"] = True
            return jsonify(resp_cached)
        else:
            NORMALIZE_CACHE.pop(cache_key, None)

    conn = None
    cursor = None

    try:
        conn = get_connection()
        cursor = conn.cursor()

        catalogo, cat_norm, nomes_norm = get_catalog_cached(cursor)

        if not catalogo:
            resp = {
                "produto": None,
                "categoria": None,
                "preco_custo": None,
                "via": "rapidfuzz",
                "score": 0.0,
                "status_normalizacao": "CATALOGO_VAZIO",
            }
            cache_set(cache_key, resp)
            return jsonify(resp)

        # ✅ filtro por marca (com sinônimos moto/motorola etc)
        marca = extrair_marca(mensagem)
        nomes_filtrados, cat_filtrado = filtrar_por_marca(nomes_norm, cat_norm, marca)

        # ✅ token filter (número + versão + alfanum)
        obrig, _ = extrair_tokens_obrigatorios(mensagem)

        obrig_sem_marca = set(obrig)
        if marca:
            obrig_sem_marca.discard(marca)

        if obrig_sem_marca:
            cat_filtrado2 = [
                (norm, orig)
                for (norm, orig) in cat_filtrado
                if obrig_sem_marca.issubset(set(norm.split()))
            ]
            if cat_filtrado2:
                cat_filtrado = cat_filtrado2
                nomes_filtrados = [x[0] for x in cat_filtrado]
            else:
                resp = {
                    "produto": None,
                    "categoria": None,
                    "preco_custo": None,
                    "via": "token_filter",
                    "score": 0.0,
                    "status_normalizacao": "NAO_ENCONTRADO_NO_CATALOGO",
                    "categoria_sugerida": detectar_categoria_por_keywords(mensagem),
                    "sugestao_produto": mensagem,
                }
                cache_set(cache_key, resp)
                return jsonify(resp)

        # --- RapidFuzz ---
        mensagem_norm = normalize_query(mensagem)
        LIMIAR = 75

        candidatos = process.extract(
            mensagem_norm,
            nomes_filtrados,
            scorer=fuzz.token_set_ratio,
            limit=8,
        )

        for produto_norm_match, score, _ in candidatos:
            produto_match = next(
                (orig for norm, orig in cat_filtrado if norm == produto_norm_match),
                None,
            )

            if not produto_match:
                continue
            if score < LIMIAR:
                continue

            if (not modelos_compativeis(mensagem, produto_match)) or (
                not versao_compativel(mensagem, produto_match)
            ):
                continue

            info = next((x for x in catalogo if x["produto"] == produto_match), None)
            resp = {
                "produto": produto_match,
                "categoria": info["categoria"] if info else None,
                "preco_custo": float(info["preco_custo"])
                if info and info.get("preco_custo") is not None
                else None,
                "via": "rapidfuzz",
                "score": float(score),
                "status_normalizacao": "OK",
            }
            cache_set(cache_key, resp)
            return jsonify(resp)

        # --- Keyword boost ---
        categoria_detectada = detectar_categoria_por_keywords(mensagem)
        if categoria_detectada:
            prefix_map = {
                "TELAS": "tela",
                "BATERIAS": "bateria",
                "TAMPAS TRASEIRAS": "tampa traseira",
                "FLEX CARGA": "flex carga",
                "FLEX BOTAO": "flex botao",
                "AUTO FALANTE CAMPAINHA": "campainha",
                "DOCKS DE CARGA": "dock",
                "CONECTORES DE CARGA AVULSO": "conector",
            }
            prefix = prefix_map.get(categoria_detectada, categoria_detectada.lower())
            tentativa_kw = normalize_query(f"{prefix} {mensagem}")

            marca2 = extrair_marca(mensagem)
            nomes_kw, cat_kw = filtrar_por_marca(nomes_norm, cat_norm, marca2)

            LIMIAR_KW = 75
            candidatos_kw = process.extract(
                tentativa_kw,
                nomes_kw,
                scorer=fuzz.token_set_ratio,
                limit=8,
            )

            for produto_norm_kw, score_kw, _ in candidatos_kw:
                produto_match_kw = next(
                    (orig for norm, orig in cat_kw if norm == produto_norm_kw),
                    None,
                )
                if not produto_match_kw:
                    continue
                if score_kw < LIMIAR_KW:
                    continue
                if (not modelos_compativeis(mensagem, produto_match_kw)) or (
                    not versao_compativel(mensagem, produto_match_kw)
                ):
                    continue

                info_kw = next(
                    (x for x in catalogo if x["produto"] == produto_match_kw),
                    None,
                )
                resp = {
                    "produto": produto_match_kw,
                    "categoria": info_kw["categoria"] if info_kw else categoria_detectada,
                    "preco_custo": float(info_kw["preco_custo"])
                    if info_kw and info_kw.get("preco_custo") is not None
                    else None,
                    "via": "keyword_boost",
                    "score": float(score_kw),
                    "status_normalizacao": "OK",
                }
                cache_set(cache_key, resp)
                return jsonify(resp)

        # ✅ Se chegou aqui: nada casou -> não chama IA direto (mantém rápido)
        # (Se você quiser, podemos condicionar IA só quando tiver dúvida real)
        resp = {
            "produto": None,
            "categoria": None,
            "preco_custo": None,
            "via": "rapidfuzz",
            "score": 0.0,
            "status_normalizacao": "NAO_ENCONTRADO_NO_CATALOGO",
            "categoria_sugerida": detectar_categoria_por_keywords(mensagem),
            "sugestao_produto": mensagem,
        }
        cache_set(cache_key, resp)
        return jsonify(resp)

    except Exception as e:
        return jsonify({"erro": str(e)}), 500

    finally:
        try:
            if cursor:
                cursor.close()
        except:
            pass
        try:
            if conn:
                conn.close()
        except:
            pass
try:
    print("🔥 Aquecendo modelo LLaMA...")
    ollama.chat(
        model="llama3:8b",
        messages=[{"role": "user", "content": "ping"}],
        options={
            "num_predict": 1,
            "temperature": 0
        }
    )
    print("✅ Modelo aquecido!")
except Exception as e:
    print("⚠️ Warm-up falhou:", e)

@app.route("/cadastrar_manual", methods=["POST"])
def cadastrar_manual():
    data = request.json or {}

    texto_original = (data.get("texto_original") or "").strip()
    marca = (data.get("marca") or "").strip()
    modelo = (data.get("modelo") or "").strip()
    categoria = (data.get("categoria") or "").strip().upper()

    if not texto_original or not marca or not modelo or not categoria:
        return jsonify({"erro": "texto_original, marca, modelo e categoria são obrigatórios"}), 400

    # ✅ monta um nome de produto consistente
    # (padrão: "<Categoria singular> <Marca> <Modelo>")
    categoria_nome = {
        "TELAS": "Tela",
        "BATERIAS": "Bateria",
        "TAMPAS TRASEIRAS": "Tampa Traseira",
        "FLEX CARGA": "Flex Carga",
        "FLEX BOTAO": "Flex Botão",
        "AUTO FALANTE CAMPAINHA": "Campainha",
        "DOCKS DE CARGA": "Dock de Carga",
        "CONECTORES DE CARGA AVULSO": "Conector de Carga",
    }.get(categoria, categoria.title())

    produto_catalogo = f"{categoria_nome} {marca} {modelo}".strip()

    conn = get_connection()
    cursor = conn.cursor()

    try:
        # 1) registra solicitação manual (log)
        cursor.execute(
            """
            INSERT INTO solicitacoes_nao_cadastradas
              (texto_original, marca, modelo, categoria_informada)
            VALUES (%s, %s, %s, %s)
            """,
            (texto_original, marca, modelo, categoria)
        )

        # 2) garante catálogo
        cursor.execute(
            "SELECT produto FROM catalogo_produtos WHERE produto=%s LIMIT 1",
            (produto_catalogo,)
        )
        exists = cursor.fetchone()

        if not exists:
            cursor.execute(
                """
                INSERT INTO catalogo_produtos (produto, categoria, preco_custo)
                VALUES (%s, %s, %s)
                """,
                (produto_catalogo, categoria, 0.0)  # custo 0 por enquanto
            )

        # 3) garante estoque (qtd = 0)
        cursor.execute(
            "SELECT produto FROM estoque_fisico WHERE produto=%s LIMIT 1",
            (produto_catalogo,)
        )
        est = cursor.fetchone()
        if not est:
            cursor.execute(
                "INSERT INTO estoque_fisico (produto, quantidade) VALUES (%s, %s)",
                (produto_catalogo, 0)
            )

        conn.commit()
        invalidate_catalog_cache()
        return jsonify({
            "status": "CADASTRO_MANUAL_E_CATALOGO_OK",
            "mensagem": "Cadastro manual registrado e item inserido no catálogo (estoque inicial 0).",
            "produto_catalogo": produto_catalogo,
            "marca": marca,
            "modelo": modelo,
            "categoria": categoria
        })

    except Exception as e:
        conn.rollback()
        return jsonify({"erro": str(e)}), 500
    finally:
        conn.close()
        
@app.route("/carrinho/adicionar", methods=["POST"])
def carrinho_adicionar():
    data = request.json or {}
    produto = (data.get("produto") or "").strip()
    categoria = (data.get("categoria") or "").strip().upper() or None
    quantidade = int(data.get("quantidade") or 1)
    solicitante_chat_id = (data.get("solicitante_chat_id") or "").strip()

    if not produto:
        return jsonify({"erro": "produto é obrigatório"}), 400
    if not solicitante_chat_id:
        return jsonify({"erro": "solicitante_chat_id é obrigatório"}), 400
    if quantidade <= 0:
        return jsonify({"erro": "quantidade inválida"}), 400

    conn = get_connection()
    cursor = conn.cursor()
    try:
        carrinho_id = get_or_create_carrinho(cursor, solicitante_chat_id)

        cursor.execute(
            """
            SELECT id, quantidade
            FROM pedidos_carrinho_itens
            WHERE carrinho_id=%s AND produto=%s
            LIMIT 1
            """,
            (carrinho_id, produto)
        )
        it = cursor.fetchone()

        if it:
            nova = int(it["quantidade"] or 0) + quantidade
            cursor.execute(
                "UPDATE pedidos_carrinho_itens SET quantidade=%s WHERE id=%s",
                (nova, it["id"])
            )
        else:
            cursor.execute(
                """
                INSERT INTO pedidos_carrinho_itens
                (carrinho_id, produto, categoria, quantidade, solicitante_chat_id)
                VALUES (%s, %s, %s, %s, %s)
                """,
                (carrinho_id, produto, categoria, quantidade, solicitante_chat_id)
            )

        conn.commit()
        return jsonify({
            "status": "ADICIONADO",
            "carrinho_id": carrinho_id,
            "produto": produto,
            "quantidade": quantidade
        })

    except Exception as e:
        conn.rollback()
        return jsonify({"erro": str(e)}), 500
    finally:
        conn.close()
                
@app.route("/carrinho/listar", methods=["GET"])
def carrinho_listar():
    solicitante_chat_id = (request.args.get("solicitante_chat_id") or "").strip()

    if not solicitante_chat_id:
        return jsonify({"erro": "solicitante_chat_id é obrigatório"}), 400

    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            """
            SELECT id
            FROM pedidos_carrinho
            WHERE status='ABERTO' AND solicitante_chat_id=%s
            ORDER BY id DESC
            LIMIT 1
            """,
            (solicitante_chat_id,)
        )
        c = cursor.fetchone()
        if not c:
            return jsonify({"status": "VAZIO", "itens": []})

        carrinho_id = c["id"]

        cursor.execute(
            """
            SELECT produto, categoria, quantidade
            FROM pedidos_carrinho_itens
            WHERE carrinho_id=%s
            ORDER BY id DESC
            """,
            (carrinho_id,)
        )
        itens = cursor.fetchall()

        return jsonify({
            "status": "OK",
            "carrinho_id": carrinho_id,
            "itens": itens
        })

    except Exception as e:
        return jsonify({"erro": str(e)}), 500
    finally:
        conn.close()
                
@app.route("/carrinho/fechar", methods=["POST"])
def carrinho_fechar():
    data = request.json or {}
    solicitante_chat_id = (data.get("solicitante_chat_id") or "").strip()

    if not solicitante_chat_id:
        return jsonify({"erro": "solicitante_chat_id é obrigatório"}), 400

    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            """
            SELECT id
            FROM pedidos_carrinho
            WHERE status='ABERTO' AND solicitante_chat_id=%s
            ORDER BY id DESC
            LIMIT 1
            """,
            (solicitante_chat_id,)
        )
        c = cursor.fetchone()
        if not c:
            return jsonify({"erro": "não há carrinho aberto"}), 400

        carrinho_id = c["id"]

        cursor.execute(
            """
            SELECT produto, categoria, quantidade
            FROM pedidos_carrinho_itens
            WHERE carrinho_id=%s
            ORDER BY id DESC
            """,
            (carrinho_id,)
        )
        itens = cursor.fetchall()

        if not itens:
            return jsonify({"erro": "carrinho vazio"}), 400

        for it in itens:
            for _ in range(int(it.get("quantidade") or 1)):
                cursor.execute(
                    """
                    INSERT INTO pedidos_fornecedor (produto, categoria, status)
                    VALUES (%s, %s, 'PENDENTE')
                    """,
                    (it["produto"], it.get("categoria"))
                )

        cursor.execute(
            "UPDATE pedidos_carrinho SET status='FECHADO' WHERE id=%s",
            (carrinho_id,)
        )

        conn.commit()
        return jsonify({
            "status": "FECHADO_OK",
            "carrinho_id": carrinho_id,
            "itens": itens
        })

    except Exception as e:
        conn.rollback()
        return jsonify({"erro": str(e)}), 500
    finally:
        conn.close()

@app.route("/routes", methods=["GET"])
def routes():
    rotas = []
    for r in app.url_map.iter_rules():
        rotas.append({"rule": str(r), "methods": sorted(list(r.methods))})
    return jsonify(sorted(rotas, key=lambda x: x["rule"]))

@app.route("/estoque/ajustar", methods=["POST"])
def ajustar_estoque():
    data = request.json or {}
    produto = (data.get("produto") or "").strip()
    quantidade = data.get("quantidade")

    if not produto or quantidade is None:
        return jsonify({"erro": "produto e quantidade são obrigatórios"}), 400

    try:
        quantidade = int(quantidade)
    except:
        return jsonify({"erro": "quantidade inválida"}), 400

    if quantidade < 0:
        return jsonify({"erro": "quantidade não pode ser negativa"}), 400

    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT produto FROM estoque_fisico WHERE produto=%s LIMIT 1", (produto,))
        est = cursor.fetchone()

        if est:
            cursor.execute("UPDATE estoque_fisico SET quantidade=%s WHERE produto=%s", (quantidade, produto))
        else:
            cursor.execute("INSERT INTO estoque_fisico (produto, quantidade) VALUES (%s,%s)", (produto, quantidade))

        conn.commit()
        return jsonify({"status": "ESTOQUE_AJUSTADO", "produto": produto, "quantidade": quantidade})
    except Exception as e:
        conn.rollback()
        return jsonify({"erro": str(e)}), 500
    finally:
        conn.close()
        
@app.route("/catalogo/buscar", methods=["GET"])
def catalogo_buscar():
    q = (request.args.get("q") or "").strip()
    if len(q) < 2:
        return jsonify({"erro": "q muito curto"}), 400

    conn = get_connection()
    cursor = conn.cursor()
    try:
        like = f"%{q}%"
        cursor.execute(
            """
            SELECT produto, categoria
            FROM catalogo_produtos
            WHERE produto LIKE %s
            ORDER BY produto ASC
            LIMIT 10
            """,
            (like,),
        )
        return jsonify({"status": "OK", "resultados": cursor.fetchall()})
    finally:
        conn.close()
        
@app.route("/catalogo/editar_produto", methods=["POST"])
def catalogo_editar_produto():
    data = request.json or {}
    produto_antigo = (data.get("produto_antigo") or "").strip()
    produto_novo = (data.get("produto_novo") or "").strip()
    categoria_nova = (data.get("categoria_nova") or "").strip().upper() or None

    if not produto_antigo or not produto_novo:
        return jsonify({"erro": "produto_antigo e produto_novo são obrigatórios"}), 400

    conn = get_connection()
    cursor = conn.cursor()

    try:
        cursor.execute("SELECT produto FROM catalogo_produtos WHERE produto=%s LIMIT 1", (produto_antigo,))
        old = cursor.fetchone()
        if not old:
            return jsonify({"erro": "produto_antigo não existe no catálogo"}), 404

        cursor.execute("SELECT produto FROM catalogo_produtos WHERE produto=%s LIMIT 1", (produto_novo,))
        exists = cursor.fetchone()
        if exists and produto_novo != produto_antigo:
            return jsonify({"erro": "produto_novo já existe no catálogo"}), 409

        if categoria_nova:
            cursor.execute(
                "UPDATE catalogo_produtos SET produto=%s, categoria=%s WHERE produto=%s",
                (produto_novo, categoria_nova, produto_antigo),
            )
        else:
            cursor.execute(
                "UPDATE catalogo_produtos SET produto=%s WHERE produto=%s",
                (produto_novo, produto_antigo),
            )

        cursor.execute("UPDATE estoque_fisico SET produto=%s WHERE produto=%s", (produto_novo, produto_antigo))

        cursor.execute(
            """
            UPDATE pedidos_carrinho_itens i
            JOIN pedidos_carrinho c ON c.id=i.carrinho_id
            SET i.produto=%s
            WHERE i.produto=%s AND c.status='ABERTO'
            """,
            (produto_novo, produto_antigo),
        )

        cursor.execute(
            "UPDATE pedidos_fornecedor SET produto=%s WHERE produto=%s AND status='PENDENTE'",
            (produto_novo, produto_antigo),
        )

        conn.commit()
        invalidate_catalog_cache()
        return jsonify({
            "status": "EDITADO_OK",
            "produto_antigo": produto_antigo,
            "produto_novo": produto_novo,
            "categoria_nova": categoria_nova
        })
    except Exception as e:
        conn.rollback()
        return jsonify({"erro": str(e)}), 500
    finally:
        conn.close()
        
# =========================
# FORNECEDORES (CRUD)
# =========================

@app.route("/fornecedores/listar", methods=["GET"])
def fornecedores_listar():
    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT id, nome, whatsapp, ativo FROM fornecedores ORDER BY ativo DESC, nome ASC")
        return jsonify({"status": "OK", "fornecedores": cursor.fetchall()})
    finally:
        conn.close()


@app.route("/fornecedores/criar", methods=["POST"])
def fornecedores_criar():
    data = request.json or {}
    nome = (data.get("nome") or "").strip()
    whatsapp_raw = (data.get("whatsapp") or "").strip()
    whatsapp = phone_to_wid(whatsapp_raw)

    if not nome or not whatsapp:
        return jsonify({"erro": "nome e whatsapp são obrigatórios"}), 400

    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            "INSERT INTO fornecedores (nome, whatsapp, ativo) VALUES (%s, %s, 1)",
            (nome, whatsapp),
        )
        conn.commit()
        return jsonify({"status": "CRIADO", "id": cursor.lastrowid, "nome": nome, "whatsapp": whatsapp})
    except Exception as e:
        conn.rollback()
        return jsonify({"erro": str(e)}), 500
    finally:
        conn.close()


@app.route("/fornecedores/editar", methods=["POST"])
def fornecedores_editar():
    data = request.json or {}
    fornecedor_id = data.get("id")
    nome = (data.get("nome") or "").strip() or None
    whatsapp_raw = (data.get("whatsapp") or "").strip()
    whatsapp = phone_to_wid(whatsapp_raw)
    ativo = data.get("ativo")

    if not fornecedor_id:
        return jsonify({"erro": "id é obrigatório"}), 400

    campos = []
    valores = []
    if nome is not None:
        campos.append("nome=%s")
        valores.append(nome)
    if whatsapp is not None:
        campos.append("whatsapp=%s")
        valores.append(whatsapp)
    if ativo is not None:
        try:
            ativo = int(ativo)
        except:
            return jsonify({"erro": "ativo inválido"}), 400
        campos.append("ativo=%s")
        valores.append(ativo)

    if not campos:
        return jsonify({"erro": "nada para editar"}), 400

    valores.append(fornecedor_id)

    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute("SELECT id FROM fornecedores WHERE id=%s LIMIT 1", (fornecedor_id,))
        if not cursor.fetchone():
            return jsonify({"erro": "fornecedor não encontrado"}), 404

        sql = "UPDATE fornecedores SET " + ", ".join(campos) + " WHERE id=%s"
        cursor.execute(sql, tuple(valores))
        conn.commit()
        return jsonify({"status": "EDITADO_OK", "id": fornecedor_id})
    except Exception as e:
        conn.rollback()
        return jsonify({"erro": str(e)}), 500
    finally:
        conn.close()


# =========================
# FECHAR CARRINHO COM FORNECEDOR
# -> cria pedidos_fornecedor
# -> retorna um texto pronto para mandar no WhatsApp
# =========================

def formatar_pedido_fornecedor_texto(nome_fornecedor: str, pedidos: list):
    linhas = []
    linhas.append("🧾 *Pedido automático*")
    linhas.append(f"Fornecedor: *{nome_fornecedor}*")
    linhas.append("")
    linhas.append("Itens:")
    for p in pedidos:
        linhas.append(f"• #{p['id']} — {p['quantidade']}x {p['produto']} ({p.get('categoria') or '—'})")
    linhas.append("")
    linhas.append("Por favor responda em até *40 minutos* usando um destes formatos:")
    linhas.append("✅ *OK #ID*")
    linhas.append("❌ *NAO TEM #ID*")
    linhas.append("")
    linhas.append("Exemplos:")
    linhas.append("OK #123")
    linhas.append("NAO TEM #123")
    linhas.append("NAO TEM #123, #130")
    return "\n".join(linhas)

@app.route("/carrinho/fechar_com_fornecedor", methods=["POST"])
def carrinho_fechar_com_fornecedor():
    data = request.json or {}
    fornecedor_id = data.get("fornecedor_id")
    solicitante_whatsapp = (data.get("solicitante_whatsapp") or "").strip()

    if not fornecedor_id:
        return jsonify({"erro": "fornecedor_id é obrigatório"}), 400
    if not solicitante_whatsapp:
        return jsonify({"erro": "solicitante_whatsapp é obrigatório"}), 400

    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            "SELECT id, nome, whatsapp, ativo FROM fornecedores WHERE id=%s LIMIT 1",
            (fornecedor_id,)
        )
        forn = cursor.fetchone()

        if not forn or int(forn.get("ativo") or 0) != 1:
            return jsonify({"erro": "fornecedor inválido/inativo"}), 400

        cursor.execute(
            """
            SELECT id
            FROM pedidos_carrinho
            WHERE status='ABERTO' AND solicitante_chat_id=%s
            ORDER BY id DESC
            LIMIT 1
            """,
            (solicitante_whatsapp,)
        )
        c = cursor.fetchone()
        if not c:
            return jsonify({"erro": "não há carrinho aberto"}), 400

        carrinho_id = c["id"]

        cursor.execute(
            """
            SELECT produto, categoria, quantidade
            FROM pedidos_carrinho_itens
            WHERE carrinho_id=%s
            ORDER BY id DESC
            """,
            (carrinho_id,)
        )
        itens = cursor.fetchall()

        if not itens:
            return jsonify({"erro": "carrinho vazio"}), 400

        pedidos_criados = []
        for it in itens:
            cursor.execute(
                """
                INSERT INTO pedidos_fornecedor
                (produto, categoria, status, fornecedor_id, solicitante_whatsapp, created_at)
                VALUES (%s, %s, 'AGUARDANDO_RESPOSTA', %s, %s, NOW())
                """,
                (it["produto"], it.get("categoria"), fornecedor_id, solicitante_whatsapp)
            )
            pedidos_criados.append({
                "id": cursor.lastrowid,
                "produto": it["produto"],
                "categoria": it.get("categoria"),
                "quantidade": int(it.get("quantidade") or 1),
            })

        cursor.execute(
            "UPDATE pedidos_carrinho SET status='ENVIADO' WHERE id=%s",
            (carrinho_id,)
        )

        conn.commit()

        texto = formatar_pedido_fornecedor_texto(forn["nome"], pedidos_criados)

        return jsonify({
            "status": "CARRINHO_ENVIADO_FORNECEDOR",
            "carrinho_id": carrinho_id,
            "fornecedor": {
                "id": forn["id"],
                "nome": forn["nome"],
                "whatsapp": forn["whatsapp"]
            },
            "pedidos": pedidos_criados,
            "mensagem_whatsapp": texto
        })

    except Exception as e:
        conn.rollback()
        return jsonify({"erro": str(e)}), 500
    finally:
        conn.close()


# =========================
# RECEBER RESPOSTA DO FORNECEDOR
# - marca pedido como CONFIRMADO ou SEM_ESTOQUE
# =========================

def parse_ids_from_text(texto: str):
    t = (texto or "").upper()

    # 1) pega #123, #45 etc
    ids_hash = re.findall(r"#\s*(\d+)", t)

    # 2) fallback: se não veio com #, tenta números isolados
    ids_plain = []
    if not ids_hash:
        ids_plain = re.findall(r"\b(\d{1,10})\b", t)

    ids = ids_hash or ids_plain
    return list({int(x) for x in ids})

def parse_fornecedor_action(texto: str):
    """
    Retorna:
      - 'CONFIRMADO'
      - 'SEM_ESTOQUE'
      - None
    """
    txt = strip_accents(texto or "").upper()
    txt = re.sub(r"\s+", " ", txt).strip()

    negativos = [
        "NAO TEM",
        "NÃO TEM",
        "SEM ESTOQUE",
        "INDISPONIVEL",
        "INDISPONÍVEL",
        "NAO POSSUO",
        "NÃO POSSUO",
        "N TEM",
        "NN",
    ]

    positivos = [
        "OK",
        "TENHO",
        "TEM SIM",
        "DISPONIVEL",
        "DISPONÍVEL",
        "POSSUO",
        "CONFIRMADO",
    ]

    # negativo primeiro para evitar conflito em frases maiores
    for termo in negativos:
        if strip_accents(termo).upper() in txt:
            return "SEM_ESTOQUE"

    for termo in positivos:
        if strip_accents(termo).upper() in txt:
            return "CONFIRMADO"

    return None


def is_pedido_expirado(created_at):
    if not created_at:
        return False
    return (datetime.now() - created_at).total_seconds() > (40 * 60)

def aumentar_estoque_produto(cursor, produto: str, quantidade: int = 1):
    produto = (produto or "").strip()

    if not produto:
        return {
            "status": "IGNORADO",
            "produto": produto,
            "quantidade_antes": 0,
            "quantidade_depois": 0
        }

    cursor.execute(
        """
        SELECT quantidade
        FROM estoque_fisico
        WHERE produto=%s
        LIMIT 1
        """,
        (produto,)
    )
    est = cursor.fetchone()

    if est:
        quantidade_antes = int(est.get("quantidade") or 0)
        quantidade_depois = quantidade_antes + quantidade

        cursor.execute(
            """
            UPDATE estoque_fisico
            SET quantidade=%s
            WHERE produto=%s
            """,
            (quantidade_depois, produto)
        )

        return {
            "status": "ATUALIZADO",
            "produto": produto,
            "quantidade_antes": quantidade_antes,
            "quantidade_depois": quantidade_depois
        }

    cursor.execute(
        """
        INSERT INTO estoque_fisico (produto, quantidade)
        VALUES (%s, %s)
        """,
        (produto, quantidade)
    )

    return {
        "status": "CRIADO",
        "produto": produto,
        "quantidade_antes": 0,
        "quantidade_depois": quantidade
    }

@app.route("/fornecedor/resposta", methods=["POST"])
def fornecedor_resposta():
    data = request.json or {}
    chat_id = (data.get("chat_id") or "").strip()
    telefone = (data.get("telefone") or "").strip()
    texto = (data.get("texto") or "").strip()
    message_id = (data.get("message_id") or "").strip()

    if not chat_id or not texto:
        return jsonify({"erro": "chat_id e texto são obrigatórios"}), 400

    telefone_digits = get_best_digits(telefone or chat_id)

    conn = get_connection()
    cursor = conn.cursor()

    try:
        # 1) encontra fornecedor
        cursor.execute(
            """
            SELECT fc.fornecedor_id, f.nome
            FROM fornecedor_chats fc
            JOIN fornecedores f ON f.id = fc.fornecedor_id
            WHERE fc.chat_id=%s
            LIMIT 1
            """,
            (chat_id,)
        )
        forn = cursor.fetchone()

        if not forn and telefone_digits:
            cursor.execute(
                """
                SELECT fc.fornecedor_id, f.nome
                FROM fornecedor_chats fc
                JOIN fornecedores f ON f.id = fc.fornecedor_id
                WHERE fc.telefone_digits=%s
                LIMIT 1
                """,
                (telefone_digits,)
            )
            forn = cursor.fetchone()

            if forn:
                cursor.execute(
                    """
                    UPDATE fornecedor_chats
                    SET chat_id=%s, telefone_digits=%s
                    WHERE fornecedor_id=%s
                    """,
                    (chat_id, telefone_digits, forn["fornecedor_id"])
                )

        if not forn:
            return jsonify({"erro": "fornecedor não encontrado pelo chat_id/telefone"}), 404

        # 2) deduplicação
        inserted = registrar_mensagem_processada(
            cursor=cursor,
            message_id=message_id,
            chat_id=chat_id,
            fornecedor_id=forn["fornecedor_id"],
            payload_texto=texto
        )

        if not inserted:
            conn.commit()
            return jsonify({
                "status": "DUPLICADA",
                "mensagem": "Essa mensagem já foi processada.",
                "atualizados": [],
                "solicitantes": []
            })

        # 3) busca pedidos abertos do fornecedor
        cursor.execute(
            """
            SELECT id, produto, status, solicitante_whatsapp, created_at
            FROM pedidos_fornecedor
            WHERE fornecedor_id=%s
              AND status='AGUARDANDO_RESPOSTA'
            ORDER BY id ASC
            """,
            (forn["fornecedor_id"],)
        )
        pedidos_abertos = cursor.fetchall()

        if not pedidos_abertos:
            conn.commit()
            return jsonify({
                "status": "SEM_PENDENCIAS",
                "mensagem": "Não há pedidos aguardando resposta para este fornecedor.",
                "atualizados": [],
                "solicitantes": []
            })

        # 4) separa expirados antes de processar a resposta
        pedidos_validos = []
        expirados = []
        for p in pedidos_abertos:
            if is_pedido_expirado(p.get("created_at")):
                cursor.execute(
                    """
                    UPDATE pedidos_fornecedor
                    SET status='EXPIRADO', processado_em=NOW()
                    WHERE id=%s
                    """,
                    (p["id"],)
                )
                expirados.append({
                    "id": p["id"],
                    "produto": p["produto"],
                    "status": "EXPIRADO"
                })
            else:
                pedidos_validos.append(p)

        if not pedidos_validos:
            conn.commit()
            return jsonify({
                "status": "SOMENTE_EXPIRADOS",
                "mensagem": "Todos os pedidos pendentes já expiraram.",
                "atualizados": [],
                "expirados": expirados,
                "solicitantes": []
            })

        # 5) parse rápido
        parsed = parse_fornecedor_resposta_padronizada(texto, pedidos_validos)

        # 6) fallback IA
        fonte_parse = "REGRA"
        if not parsed.get("intent"):
            ia = parse_fornecedor_resposta_com_ia(texto, pedidos_validos)
            if ia.get("intent") and ia.get("intent") != "UNKNOWN" and ia.get("confidence") == "HIGH":
                parsed = {
                    "intent": ia["intent"],
                    "ids_available": ia["ids_available"],
                    "ids_unavailable": ia["ids_unavailable"],
                    "raw": texto
                }
                fonte_parse = "IA"

        if not parsed.get("intent"):
            conn.commit()
            return jsonify({
                "status": "IGNORADO",
                "mensagem": "Não consegui interpretar a resposta. Use por exemplo: 'tem todos', 'nao tem nenhum', 'so tem o #123' ou 'tem todos menos #123'.",
                "expirados": expirados,
                "atualizados": [],
                "solicitantes": []
            })

        mapa = resolver_mapa_final_resposta(parsed, pedidos_validos)
        ids_available = set(mapa["ids_available"])
        ids_unavailable = set(mapa["ids_unavailable"])

        atualizados = []
        solicitantes = set()

        for row in pedidos_validos:
            pid = int(row["id"])

            if pid in ids_available:
                novo_status = "CONFIRMADO"
                resposta_fornecedor = "OK"
            elif pid in ids_unavailable:
                novo_status = "SEM_ESTOQUE"
                resposta_fornecedor = "NAO_TEM"
            else:
                continue

            estoque_movimento = None
            if novo_status == "CONFIRMADO":
                estoque_movimento = aumentar_estoque_produto(
                    cursor,
                    row["produto"],
                    1
                )
            cursor.execute(
                """
                UPDATE pedidos_fornecedor
                SET status=%s,
                    resposta_fornecedor=%s,
                    finalizado_em=NOW(),
                    processado_em=NOW(),
                    texto_resposta_fornecedor=%s
                WHERE id=%s
                """,
                (novo_status, resposta_fornecedor, texto, pid)
            )

            atualizados.append({
                "id": pid,
                "produto": row["produto"],
                "status": novo_status
            })

            if row.get("solicitante_whatsapp"):
                solicitantes.add(row["solicitante_whatsapp"])

        conn.commit()

        return jsonify({
            "status": "ATUALIZADO",
            "fonte_parse": fonte_parse,
            "fornecedor": {
                "id": forn["fornecedor_id"],
                "nome": forn["nome"]
            },
            "atualizados": atualizados,
            "expirados": expirados,
            "solicitantes": list(solicitantes)
        })

    except Exception as e:
        conn.rollback()
        return jsonify({"erro": str(e)}), 500
    finally:
        conn.close()
            
@app.route("/pedidos_fornecedor/info", methods=["GET"])
def pedidos_fornecedor_info():
    pid = request.args.get("id")
    if not pid:
        return jsonify({"erro": "id é obrigatório"}), 400

    try:
        pid = int(pid)
    except:
        return jsonify({"erro": "id inválido"}), 400

    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            "SELECT id, produto, status, solicitante_whatsapp, fornecedor_id FROM pedidos_fornecedor WHERE id=%s LIMIT 1",
            (pid,)
        )
        row = cursor.fetchone()
        if not row:
            return jsonify({"erro": "pedido não encontrado"}), 404

        return jsonify({
            "status": "OK",
            "id": row["id"],
            "produto": row["produto"],
            "pedido_status": row["status"],
            "solicitante_whatsapp": row.get("solicitante_whatsapp"),
            "fornecedor_id": row.get("fornecedor_id"),
        })
    finally:
        conn.close()
        
@app.route("/conversas/identificar", methods=["POST"])
def conversas_identificar():
    data = request.json or {}
    chat_id = (data.get("chat_id") or "").strip()
    telefone_digits = get_best_digits(data.get("telefone") or chat_id)

    if not chat_id:
        return jsonify({"erro": "chat_id é obrigatório"}), 400

    conn = get_connection()
    cursor = conn.cursor()
    try:
        # 1) primeiro tenta achar chat já vinculado ao fornecedor
        cursor.execute(
            """
            SELECT fc.fornecedor_id, f.nome, f.whatsapp
            FROM fornecedor_chats fc
            JOIN fornecedores f ON f.id = fc.fornecedor_id
            WHERE fc.chat_id=%s
            LIMIT 1
            """,
            (chat_id,)
        )
        fc = cursor.fetchone()
        if fc:
            upsert_conversa(cursor, chat_id, telefone_digits, "FORNECEDOR", "LIVRE", {})
            conn.commit()
            return jsonify({
                "status": "OK",
                "tipo": "FORNECEDOR",
                "fornecedor_id": fc["fornecedor_id"],
                "nome": fc["nome"],
                "whatsapp": fc["whatsapp"],
            })

        # 1.1) tenta achar por telefone_digits já vinculado em fornecedor_chats
        if telefone_digits:
            cursor.execute(
                """
                SELECT fc.fornecedor_id, f.nome, f.whatsapp
                FROM fornecedor_chats fc
                JOIN fornecedores f ON f.id = fc.fornecedor_id
                WHERE fc.telefone_digits=%s
                LIMIT 1
                """,
                (telefone_digits,)
            )
            fc_digits = cursor.fetchone()
            if fc_digits:
                cursor.execute(
                    """
                    INSERT INTO fornecedor_chats (fornecedor_id, chat_id, telefone_digits)
                    VALUES (%s, %s, %s)
                    ON DUPLICATE KEY UPDATE
                        fornecedor_id=VALUES(fornecedor_id),
                        telefone_digits=VALUES(telefone_digits)
                    """,
                    (fc_digits["fornecedor_id"], chat_id, telefone_digits)
                )
                upsert_conversa(cursor, chat_id, telefone_digits, "FORNECEDOR", "LIVRE", {})
                conn.commit()
                return jsonify({
                    "status": "OK",
                    "tipo": "FORNECEDOR",
                    "fornecedor_id": fc_digits["fornecedor_id"],
                    "nome": fc_digits["nome"],
                    "whatsapp": fc_digits["whatsapp"],
                })

        # 2) se não achou por chat, tenta pelo telefone_digits no cadastro do fornecedor
        cursor.execute("SELECT id, nome, whatsapp FROM fornecedores WHERE whatsapp IS NOT NULL")
        fornecedores = cursor.fetchall()

        for f in fornecedores:
            f_digits = get_best_digits(f["whatsapp"])
            if f_digits and telefone_digits and f_digits == telefone_digits:
                cursor.execute(
                    """
                    INSERT INTO fornecedor_chats (fornecedor_id, chat_id, telefone_digits)
                    VALUES (%s, %s, %s)
                    ON DUPLICATE KEY UPDATE
                        fornecedor_id=VALUES(fornecedor_id),
                        telefone_digits=VALUES(telefone_digits)
                    """,
                    (f["id"], chat_id, telefone_digits)
                )

                upsert_conversa(cursor, chat_id, telefone_digits, "FORNECEDOR", "LIVRE", {})
                conn.commit()
                return jsonify({
                    "status": "OK",
                    "tipo": "FORNECEDOR",
                    "fornecedor_id": f["id"],
                    "nome": f["nome"],
                    "whatsapp": f["whatsapp"],
                })

        # 3) caso contrário, registra como usuário
        upsert_conversa(cursor, chat_id, telefone_digits, "USUARIO", "LIVRE", {})
        conn.commit()

        return jsonify({
            "status": "OK",
            "tipo": "USUARIO"
        })

    except Exception as e:
        conn.rollback()
        return jsonify({"erro": str(e)}), 500
    finally:
        conn.close()


@app.route("/fornecedor/vincular_chat", methods=["POST"])
def fornecedor_vincular_chat():
    data = request.json or {}
    fornecedor_id = data.get("fornecedor_id")
    chat_id = (data.get("chat_id") or "").strip()

    if not fornecedor_id:
        return jsonify({"erro": "fornecedor_id é obrigatório"}), 400
    if not chat_id:
        return jsonify({"erro": "chat_id é obrigatório"}), 400

    telefone_digits = get_best_digits(chat_id)
    if not telefone_digits:
        return jsonify({"erro": "chat_id inválido para extração de dígitos"}), 400

    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            "SELECT id, nome, whatsapp FROM fornecedores WHERE id=%s LIMIT 1",
            (fornecedor_id,)
        )
        f = cursor.fetchone()
        if not f:
            return jsonify({"erro": "fornecedor não encontrado"}), 404

        cursor.execute(
            """
            INSERT INTO fornecedor_chats (fornecedor_id, chat_id, telefone_digits)
            VALUES (%s, %s, %s)
            ON DUPLICATE KEY UPDATE
                fornecedor_id=VALUES(fornecedor_id),
                telefone_digits=VALUES(telefone_digits)
            """,
            (fornecedor_id, chat_id, telefone_digits)
        )

        upsert_conversa(cursor, chat_id, telefone_digits, "FORNECEDOR", "LIVRE", {})
        conn.commit()

        return jsonify({
            "status": "OK",
            "mensagem": "chat do fornecedor vinculado",
            "fornecedor": {
                "id": f["id"],
                "nome": f["nome"],
                "whatsapp": f["whatsapp"]
            },
            "chat_id": chat_id,
            "telefone_digits": telefone_digits
        })
    except Exception as e:
        conn.rollback()
        return jsonify({"erro": str(e)}), 500
    finally:
        conn.close()


@app.route("/conversas/obter", methods=["POST"])
def conversas_obter():
    data = request.json or {}
    chat_id = (data.get("chat_id") or "").strip()

    if not chat_id:
        return jsonify({"erro": "chat_id é obrigatório"}), 400

    conn = get_connection()
    cursor = conn.cursor()
    try:
        cursor.execute(
            "SELECT id, chat_id, telefone_digits, tipo, estado, contexto_json, ativo FROM conversas WHERE chat_id=%s LIMIT 1",
            (chat_id,)
        )
        row = cursor.fetchone()
        if not row:
            return jsonify({"status": "NAO_ENCONTRADA"}), 404

        contexto = {}
        try:
            if row.get("contexto_json"):
                contexto = json.loads(row["contexto_json"])
        except:
            contexto = {}

        return jsonify({
            "status": "OK",
            "conversa": {
                "id": row["id"],
                "chat_id": row["chat_id"],
                "telefone_digits": row["telefone_digits"],
                "tipo": row["tipo"],
                "estado": row["estado"],
                "contexto": contexto,
                "ativo": row["ativo"],
            }
        })
    finally:
        conn.close()


@app.route("/conversas/atualizar", methods=["POST"])
def conversas_atualizar():
    data = request.json or {}
    chat_id = (data.get("chat_id") or "").strip()
    estado = (data.get("estado") or "").strip() or "LIVRE"
    tipo = (data.get("tipo") or "").strip() or "USUARIO"
    contexto = data.get("contexto") or {}

    if not chat_id:
        return jsonify({"erro": "chat_id é obrigatório"}), 400

    conn = get_connection()
    cursor = conn.cursor()
    try:
        telefone_digits = get_best_digits(chat_id)
        upsert_conversa(cursor, chat_id, telefone_digits, tipo, estado, contexto)
        conn.commit()
        return jsonify({"status": "OK"})
    except Exception as e:
        conn.rollback()
        return jsonify({"erro": str(e)}), 500
    finally:
        conn.close()

if __name__ == "__main__":
    NORMALIZE_CACHE.clear()
    app.run(debug=True, port=5000)