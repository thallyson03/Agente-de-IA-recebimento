"""Laço do agente: modelo + ferramentas, com histórico por lead.

Usa a API da xAI (Grok) no formato OpenAI Chat Completions.
"""
import json
from dataclasses import dataclass
from uuid import uuid4

from openai import AsyncOpenAI

from app import db
from app.agente.ferramentas import FERRAMENTAS, Contexto, executar
from app.agente.prompt import montar_prompt
from app.config import settings

cliente_ia = AsyncOpenAI(
    api_key=settings.xai_api_key or "ausente",
    base_url=settings.xai_base_url.rstrip("/"),
)

MSG_FALLBACK = "Desculpe, tive uma instabilidade aqui. Vou pedir para alguém da nossa equipe te ajudar."


@dataclass
class Resposta:
    texto: str
    transferir_motivo: str | None = None
    acordo: dict | None = None


def _ferramentas_openai() -> list[dict]:
    """Converte o schema interno (estilo Anthropic) para tools OpenAI/xAI."""
    saida = []
    for f in FERRAMENTAS:
        saida.append({
            "type": "function",
            "function": {
                "name": f["name"],
                "description": f.get("description", ""),
                "parameters": f.get("input_schema") or {"type": "object", "properties": {}},
            },
        })
    return saida


def _cortar_historico(hist: list) -> list:
    """Mantém as últimas N mensagens, começando sempre numa mensagem de texto do cliente."""
    if len(hist) <= settings.historico_max_mensagens:
        return hist
    inicio = len(hist) - settings.historico_max_mensagens
    while inicio < len(hist) and not (
        hist[inicio].get("role") == "user" and isinstance(hist[inicio].get("content"), str)
    ):
        inicio += 1
    return hist[inicio:]


def _normalizar_historico(hist: list) -> list:
    """Aceita histórico antigo (blocos Anthropic) e o formato OpenAI atual."""
    saida = []
    for msg in hist:
        role = msg.get("role")
        content = msg.get("content")
        if role == "user" and isinstance(content, str):
            saida.append({"role": "user", "content": content})
        elif role == "assistant" and isinstance(content, str):
            item = {"role": "assistant", "content": content}
            if msg.get("tool_calls"):
                item["tool_calls"] = msg["tool_calls"]
            saida.append(item)
        elif role == "assistant" and isinstance(content, list):
            textos = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
            tool_calls = []
            for b in content:
                if not isinstance(b, dict) or b.get("type") != "tool_use":
                    continue
                tool_calls.append({
                    "id": b.get("id") or f"call_{uuid4().hex[:24]}",
                    "type": "function",
                    "function": {
                        "name": b.get("name", ""),
                        "arguments": json.dumps(b.get("input") or {}, ensure_ascii=False),
                    },
                })
            item = {"role": "assistant", "content": "\n".join(t for t in textos if t) or None}
            if tool_calls:
                item["tool_calls"] = tool_calls
            saida.append(item)
        elif role == "user" and isinstance(content, list):
            for b in content:
                if isinstance(b, dict) and b.get("type") == "tool_result":
                    saida.append({
                        "role": "tool",
                        "tool_call_id": b.get("tool_use_id", ""),
                        "content": b.get("content", ""),
                    })
        elif role == "tool":
            saida.append({
                "role": "tool",
                "tool_call_id": msg.get("tool_call_id", ""),
                "content": content if isinstance(content, str) else str(content),
            })
        elif role == "system" and isinstance(content, str):
            saida.append({"role": "system", "content": content})
    return saida


def _mensagens_api(prompt: str, hist: list) -> list[dict]:
    return [{"role": "system", "content": prompt}, *_normalizar_historico(_cortar_historico(hist))]


async def responder(lead_id: int, mensagens_cliente: list[str]) -> Resposta:
    if not settings.xai_api_key:
        raise RuntimeError("XAI_API_KEY não configurada")

    texto_cliente = "\n".join(mensagens_cliente)
    prompt = montar_prompt(consulta=texto_cliente)
    with db.Sessao() as s:
        conv = s.get(db.Conversa, lead_id) or db.Conversa(
            lead_id=lead_id, historico=[], identidade_verificada=False, tentativas_identidade=0)
        s.add(conv)
        hist = list(conv.historico or [])
        hist.append({"role": "user", "content": texto_cliente})
        ctx = Contexto(lead_id, conv)

        texto_final = ""
        for _ in range(settings.max_iteracoes_ferramentas):
            r = await cliente_ia.chat.completions.create(
                model=settings.modelo,
                max_tokens=1024,
                messages=_mensagens_api(prompt, hist),
                tools=_ferramentas_openai(),
            )
            escolha = r.choices[0]
            msg = escolha.message
            texto_final = (msg.content or "").strip()

            assistente: dict = {"role": "assistant", "content": msg.content}
            tool_calls = msg.tool_calls or []
            if tool_calls:
                assistente["tool_calls"] = [
                    {
                        "id": tc.id,
                        "type": "function",
                        "function": {
                            "name": tc.function.name,
                            "arguments": tc.function.arguments or "{}",
                        },
                    }
                    for tc in tool_calls
                ]
            hist.append(assistente)

            if escolha.finish_reason != "tool_calls" and not tool_calls:
                break

            for tc in tool_calls:
                try:
                    entrada = json.loads(tc.function.arguments or "{}")
                    if not isinstance(entrada, dict):
                        entrada = {}
                except Exception:
                    entrada = {}
                resultado = await executar(tc.function.name, entrada, ctx)
                hist.append({
                    "role": "tool",
                    "tool_call_id": tc.id,
                    "content": resultado,
                })
        else:
            texto_final = texto_final or MSG_FALLBACK
            ctx.transferir_motivo = ctx.transferir_motivo or "agente excedeu o limite de passos"

        conv.historico = _cortar_historico(hist)
        conv.atualizada_em = db.agora()
        s.commit()

    return Resposta(texto=texto_final or MSG_FALLBACK,
                    transferir_motivo=ctx.transferir_motivo, acordo=ctx.acordo_fechado)
