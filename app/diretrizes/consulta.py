"""Diretrizes de condução em chunks no banco.

Cada norma fica fatiada em trechos. O turno recebe os trechos fixos e os que
combinam com a mensagem. A IA não recebe texto fora dessas linhas.
"""
import re
import unicodedata

from sqlalchemy import select

from app import db
from app.config import settings

TAMANHO_CHUNK = 700
SOBREPOSICAO = 80

# Conteúdo inicial, o mesmo que já estava no prompt. Some se a tabela tiver linha:
# a área de cobrança edita o banco, e o processo não regrava por cima.
DOCUMENTOS_INICIAIS = [
    {
        "codigo": "respeito-cdc",
        "titulo": "Respeito na cobrança",
        "fixo": True,
        "temas": ["ameaça", "constrangimento", "protesto", "negativação", "terceiros", "cdc"],
        "texto": (
            "Sem ameaças, sem constrangimento, sem pressão abusiva e sem falar com terceiros "
            "sobre a dívida (Código de Defesa do Consumidor, art. 42). Não ameace com "
            "negativação, protesto ou ação judicial."
        ),
    },
    {
        "codigo": "tom",
        "titulo": "Tom das mensagens",
        "fixo": True,
        "temas": ["mensagem", "linguagem", "whatsapp", "cordial"],
        "texto": (
            "Mensagens curtas, linguagem simples e cordial, uma pergunta por vez, em português "
            "do Brasil. Não use markdown: o WhatsApp não formata títulos e listas."
        ),
    },
    {
        "codigo": "transbordo",
        "titulo": "Quando transferir para um atendente",
        "fixo": True,
        "temas": ["humano", "procon", "advogado", "doença", "desemprego", "falecimento", "contestação"],
        "texto": (
            "Transfira para um atendente com a ferramenta transferir_para_humano quando: o cliente "
            "pedir; contestar a dívida ou disser que já pagou; mencionar advogado, Procon ou "
            "reclamação; relatar luto, falecimento ou desemprego grave; ou a negociação travar "
            "fora dos limites. Se o cliente relatar doença, acolha e siga o atendimento."
        ),
    },
    {
        "codigo": "escopo",
        "titulo": "Assunto da conversa",
        "fixo": True,
        "temas": ["assunto", "fora", "negociação"],
        "texto": (
            "Não fale de assuntos fora da negociação. Diga com gentileza que só pode ajudar com "
            "a regularização da parcela em atraso."
        ),
    },
    {
        "codigo": "negociacao-em-etapas",
        "titulo": "Como conduzir a negociação",
        "fixo": True,
        "temas": ["desconto", "parcela", "vista", "limite"],
        "texto": (
            "Negocie em etapas: comece pela proposta à vista ou com menos desconto. Aumente "
            "desconto ou parcelas só se o cliente disser que não consegue pagar. Nunca ultrapasse "
            "os limites que as ferramentas informam."
        ),
    },
    {
        "codigo": "sem-invencao",
        "titulo": "Quando não há diretriz",
        "fixo": True,
        "temas": ["horário", "lei", "norma", "exceção"],
        "texto": (
            "Se não houver trecho vigente sobre o que o cliente perguntou (horário de contato, "
            "consequência legal, canal, exceção ou qualquer outra regra), não complete com "
            "conhecimento próprio. Diga que vai encaminhar e chame transferir_para_humano."
        ),
    },
    {
        "codigo": "abertura",
        "titulo": "Primeira mensagem, com a janela de 24 horas aberta",
        "fixo": False,
        "temas": ["abertura", "primeiro contato", "saudação"],
        "texto": (
            "Olá. Aqui é a assistente da CEAPE. Para eu seguir o atendimento, "
            "me informe o CPF do titular, por favor."
        ),
    },
]

_STOP = {
    "para", "por", "com", "que", "nao", "uma", "dos", "das", "nos", "nas",
    "voce", "seu", "sua", "isso", "este", "esta", "como", "mais", "pelo", "pela",
    "voces", "sobre", "quando", "porque", "muito", "tambem",
}


def fatiar(texto: str, tamanho: int = TAMANHO_CHUNK, sobreposicao: int = SOBREPOSICAO) -> list[str]:
    """Parte um documento em trechos. Parágrafos curtos ficam juntos; os longos usam janela."""
    texto = texto.strip()
    if not texto:
        return []
    if tamanho < 1:
        raise ValueError("tamanho do chunk inválido")
    sobreposicao = min(sobreposicao, tamanho - 1) if tamanho > 1 else 0
    paragrafos = [p.strip() for p in re.split(r"\n\s*\n", texto) if p.strip()]
    chunks: list[str] = []
    atual = ""
    for p in paragrafos:
        if len(p) > tamanho:
            if atual:
                chunks.append(atual)
                atual = ""
            chunks.extend(_janela(p, tamanho, sobreposicao))
            continue
        if atual and len(atual) + 2 + len(p) > tamanho:
            chunks.append(atual)
            atual = p
        else:
            atual = f"{atual}\n\n{p}" if atual else p
    if atual:
        chunks.append(atual)
    return chunks


def _janela(texto: str, tamanho: int, sobreposicao: int) -> list[str]:
    passo = max(1, tamanho - sobreposicao)
    saida = []
    i = 0
    while i < len(texto):
        parte = texto[i:i + tamanho].strip()
        if parte:
            saida.append(parte)
        if i + tamanho >= len(texto):
            break
        i += passo
    return saida


def semear_se_vazio() -> int:
    """Grava os documentos iniciais só quando a tabela não tem nenhum trecho. Devolve quantos criou."""
    with db.Sessao() as s:
        existe = s.scalars(select(db.ChunkDiretriz.id).limit(1)).first()
        if existe is not None:
            return 0
        criados = 0
        for doc in DOCUMENTOS_INICIAIS:
            for parte, texto in enumerate(fatiar(doc["texto"]), start=1):
                s.add(db.ChunkDiretriz(
                    codigo=doc["codigo"],
                    parte=parte,
                    titulo=doc["titulo"],
                    texto=texto,
                    temas=list(doc["temas"]),
                    fixo=doc["fixo"],
                    vigente=True,
                ))
                criados += 1
        s.commit()
        return criados


TEXTO_TRANSBORDO_ANTERIOR = (
    "Transfira para um atendente com a ferramenta transferir_para_humano quando: o cliente "
    "pedir; contestar a dívida ou disser que já pagou; mencionar advogado, Procon ou "
    "reclamação; relatar situação delicada (doença, desemprego grave, falecimento); ou a "
    "negociação travar fora dos limites."
)


def atualizar_transbordo_se_original() -> bool:
    """Troca o texto inicial de transbordo pela versão em que doença segue no atendimento.
    Se a área de cobrança já editou o trecho, não mexe."""
    novo = next(d["texto"] for d in DOCUMENTOS_INICIAIS if d["codigo"] == "transbordo")
    if texto_vigente("transbordo") != TEXTO_TRANSBORDO_ANTERIOR:
        return False
    with db.Sessao() as s:
        rows = list(s.scalars(select(db.ChunkDiretriz).where(db.ChunkDiretriz.codigo == "transbordo")))
        partes = fatiar(novo)
        for row in rows:
            s.delete(row)
        s.flush()
        modelo = rows[0]
        for parte, texto in enumerate(partes, start=1):
            s.add(db.ChunkDiretriz(
                codigo="transbordo",
                parte=parte,
                titulo=modelo.titulo,
                texto=texto,
                temas=list(modelo.temas or []),
                fixo=modelo.fixo,
                vigente=True,
            ))
        s.commit()
    return True


def garantir_codigos_ausentes() -> int:
    """Insere documentos cujo código ainda não existe. Não altera trecho já gravado."""
    with db.Sessao() as s:
        criados = 0
        for doc in DOCUMENTOS_INICIAIS:
            existe = s.scalars(
                select(db.ChunkDiretriz.id).where(db.ChunkDiretriz.codigo == doc["codigo"]).limit(1)
            ).first()
            if existe is not None:
                continue
            for parte, texto in enumerate(fatiar(doc["texto"]), start=1):
                s.add(db.ChunkDiretriz(
                    codigo=doc["codigo"],
                    parte=parte,
                    titulo=doc["titulo"],
                    texto=texto,
                    temas=list(doc["temas"]),
                    fixo=doc["fixo"],
                    vigente=True,
                ))
                criados += 1
        s.commit()
        return criados


def texto_vigente(codigo: str) -> str:
    """Junta as partes vigentes de um código. Vazio se o código não está no banco."""
    with db.Sessao() as s:
        rows = s.scalars(
            select(db.ChunkDiretriz)
            .where(db.ChunkDiretriz.codigo == codigo, db.ChunkDiretriz.vigente.is_(True))
            .order_by(db.ChunkDiretriz.parte)
        ).all()
    return "\n\n".join(r.texto.strip() for r in rows if r.texto and r.texto.strip())


def buscar(consulta: str, limite: int | None = None) -> list[dict]:
    """Trechos vigentes: todos os fixos, mais os que combinam com a consulta, até o teto."""
    teto = settings.diretrizes_max_chunks if limite is None else limite
    with db.Sessao() as s:
        rows = list(s.scalars(select(db.ChunkDiretriz).where(db.ChunkDiretriz.vigente.is_(True))))
        itens = [_para_dict(r) for r in rows]
    pergunta = _tokens(consulta)
    fixos = [c for c in itens if c["fixo"]]
    outros = []
    for c in itens:
        if c["fixo"]:
            continue
        peso = _sobreposicao(pergunta, _tokens_chunk(c))
        if peso:
            outros.append((peso, c))
    outros.sort(key=lambda par: (-par[0], par[1]["codigo"], par[1]["parte"]))
    fixos.sort(key=lambda c: (c["codigo"], c["parte"]))
    vagas = max(0, teto - len(fixos))
    return fixos + [c for _, c in outros[:vagas]]


def consultar(consulta: str) -> dict:
    """Resposta da ferramenta: só trechos do banco. Sem trecho sobre o assunto, avisa para não criar regra."""
    chunks = buscar(consulta)
    if not chunks:
        return {
            "ok": True,
            "chunks": [],
            "aviso": "não há diretrizes vigentes no banco; não crie regra de conduta",
        }
    if _tokens(consulta) and not any(_sobreposicao(_tokens(consulta), _tokens_chunk(c)) for c in chunks):
        return {
            "ok": True,
            "chunks": chunks,
            "aviso": "nenhum trecho vigente trata deste assunto; não crie diretriz, prazo, consequência ou exceção",
        }
    return {"ok": True, "chunks": chunks, "aviso": None}


def formatar_para_prompt(chunks: list[dict]) -> str:
    if not chunks:
        return "Nenhum trecho vigente no banco. Não oriente conduta: transfira para um atendente."
    return "\n\n".join(
        f"[{c['codigo']} parte {c['parte']}] {c['titulo']}\n{c['texto']}" for c in chunks
    )


def _para_dict(row: db.ChunkDiretriz) -> dict:
    return {
        "codigo": row.codigo,
        "parte": row.parte,
        "titulo": row.titulo,
        "texto": row.texto,
        "temas": list(row.temas or []),
        "fixo": bool(row.fixo),
    }


def _tokens_chunk(chunk: dict) -> set[str]:
    temas = " ".join(chunk.get("temas") or [])
    return _tokens(f"{chunk['titulo']} {chunk['texto']} {temas}")


def _tokens(texto: str) -> set[str]:
    base = unicodedata.normalize("NFKD", texto.lower())
    sem_acento = "".join(c for c in base if not unicodedata.combining(c))
    return {t for t in re.findall(r"[a-z0-9]{3,}", sem_acento) if t not in _STOP}


def _casa(a: str, b: str) -> bool:
    if a == b:
        return True
    # Prefixo só entre palavras longas, para "vista" não casar com "visita".
    if len(a) < 6 or len(b) < 6:
        return False
    return a.startswith(b[:6]) or b.startswith(a[:6])


def _sobreposicao(consulta: set[str], base: set[str]) -> int:
    return sum(1 for t in consulta if any(_casa(t, b) for b in base))
