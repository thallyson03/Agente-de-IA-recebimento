"""Áudio e imagem do cliente viram texto antes de chegar à Clara.

Áudio: transcrição com Whisper na Groq. Imagem: descrição curta com um modelo de visão.
O arquivo é baixado em memória e descartado; nada é gravado em disco.
"""
import base64
import logging
import re

import httpx

from app.config import settings

log = logging.getLogger("midia")

TIPOS_AUDIO = {"voice", "audio"}
TIPOS_IMAGEM = {"picture"}
EXTENSOES_IMAGEM = {"jpg", "jpeg", "png", "webp"}
TIPOS_IGNORADOS = {"sticker"}
LIMITE_AUDIO = 25 * 1024 * 1024
LIMITE_IMAGEM = 4 * 1024 * 1024   # limite da Groq para imagem em base64

AUDIO_FALHOU = "[O cliente enviou um áudio que não foi possível entender.]"
IMAGEM_FALHOU = "[O cliente enviou uma imagem que não foi possível ler.]"

PROMPT_TRANSCRICAO = "Conversa de WhatsApp em português do Brasil sobre um contrato de microcrédito do CEAPE."

PROMPT_VISAO = """Você descreve imagens enviadas por um cliente numa conversa de cobrança de microcrédito.
Responda em português, em no máximo três frases curtas, só com o que está visível.
- Comprovante de pagamento ou Pix: diga o tipo, o valor, a data e o nome de quem recebeu.
- Boleto: diga o valor e o vencimento.
- Documento pessoal (RG, CPF, CNH): diga apenas o tipo de documento. Não copie números, nomes ou datas.
- Outra imagem: descreva em uma frase.
Nunca transcreva CPF, número de documento, conta, agência, chave Pix ou código de barras.
Não afirme que um pagamento foi confirmado; descreva apenas o que a imagem mostra."""


def extensao(nome: str) -> str:
    return nome.rsplit(".", 1)[-1].lower() if "." in nome else ""


def classificar(tipo: str, anexo_tipo: str, nome: str) -> str:
    """'audio', 'imagem', 'ignorar' ou 'outro'."""
    t = (anexo_tipo or tipo or "").lower()
    if t in TIPOS_AUDIO:
        return "audio"
    if t in TIPOS_IMAGEM or (t == "file" and extensao(nome) in EXTENSOES_IMAGEM):
        return "imagem"
    if t in TIPOS_IGNORADOS:
        return "ignorar"
    return "outro"


def _texto_outro(tipo: str, nome: str) -> str:
    ext = extensao(nome)
    descricao = f"um arquivo {ext.upper()}" if ext else (f"uma mensagem do tipo {tipo}" if tipo else "um arquivo")
    return f"[O cliente enviou {descricao}, que o atendimento automático não consegue abrir.]"


async def baixar(link: str, limite: int) -> tuple[bytes, str, str]:
    """Retorna (conteúdo, content-type, nome do arquivo final, após redirecionamentos)."""
    async with httpx.AsyncClient(timeout=30, follow_redirects=True) as c:
        async with c.stream("GET", link) as r:
            r.raise_for_status()
            tamanho = int(r.headers.get("content-length") or 0)
            if tamanho > limite:
                raise ValueError(f"arquivo grande demais ({tamanho} bytes)")
            partes, total = [], 0
            async for bloco in r.aiter_bytes():
                total += len(bloco)
                if total > limite:
                    raise ValueError("arquivo grande demais")
                partes.append(bloco)
            nome = r.url.path.rsplit("/", 1)[-1] or "arquivo"
            tipo = (r.headers.get("content-type") or "").split(";")[0].strip()
            return b"".join(partes), tipo, nome


def _cliente():
    from app.agente.agente import cliente_ia
    return cliente_ia


async def transcrever(conteudo: bytes, nome: str) -> str:
    r = await _cliente().audio.transcriptions.create(
        model=settings.modelo_transcricao,
        file=(nome, conteudo),
        language="pt",
        prompt=PROMPT_TRANSCRICAO,
        temperature=0,
    )
    return (getattr(r, "text", "") or "").strip()


async def descrever_imagem(conteudo: bytes, content_type: str) -> str:
    mime = content_type if content_type.startswith("image/") else "image/jpeg"
    url = f"data:{mime};base64,{base64.b64encode(conteudo).decode()}"
    extra = {"reasoning_effort": "none"} if settings.modelo_visao.startswith("qwen/") else {}
    r = await _cliente().chat.completions.create(
        model=settings.modelo_visao,
        temperature=0.2,
        max_tokens=300,
        messages=[
            {"role": "system", "content": PROMPT_VISAO},
            {"role": "user", "content": [
                {"type": "text", "text": "Descreva a imagem enviada pelo cliente."},
                {"type": "image_url", "image_url": {"url": url}},
            ]},
        ],
        extra_body=extra or None,
    )
    texto = r.choices[0].message.content or ""
    return re.sub(r"<think>.*?</think>", "", texto, flags=re.S).strip()


async def para_texto(lead_id: int, tipo: str, anexo_tipo: str, link: str, nome: str) -> str | None:
    """Texto que entra no histórico no lugar da mídia. None = ignorar a mensagem."""
    classe = classificar(tipo, anexo_tipo, nome)
    if classe == "ignorar":
        return None
    if classe == "outro" or not settings.midia_habilitada or not link.startswith("http"):
        if classe == "audio":
            return AUDIO_FALHOU
        if classe == "imagem":
            return IMAGEM_FALHOU
        return _texto_outro(tipo, nome)
    try:
        if classe == "audio":
            conteudo, _, nome_final = await baixar(link, LIMITE_AUDIO)
            texto = await transcrever(conteudo, nome_final)
            log.info("lead %s: áudio transcrito (%d bytes, %d caracteres)", lead_id, len(conteudo), len(texto))
            return f"[Áudio do cliente, transcrito] {texto}" if texto else AUDIO_FALHOU
        conteudo, content_type, _ = await baixar(link, LIMITE_IMAGEM)
        texto = await descrever_imagem(conteudo, content_type)
        log.info("lead %s: imagem descrita (%d bytes, %d caracteres)", lead_id, len(conteudo), len(texto))
        return f"[Imagem enviada pelo cliente] {texto}" if texto else IMAGEM_FALHOU
    except Exception as e:
        # A mensagem de erro do httpx traz a URL do anexo; registra só o tipo e o status.
        status = getattr(getattr(e, "response", None), "status_code", "")
        log.warning("lead %s: falha ao processar %s (%s %s)", lead_id, classe, type(e).__name__, status)
        return AUDIO_FALHOU if classe == "audio" else IMAGEM_FALHOU


class SemLinksDeMidia(logging.Filter):
    """Os links de anexo da Kommo baixam sem token; não podem aparecer no log."""

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        return "/attachments/" not in msg and "kommo.com/download/" not in msg
