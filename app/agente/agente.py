"""Laço do agente: modelo + ferramentas, com histórico por lead.

Usa a API da Groq no formato OpenAI Chat Completions.
Os modelos gpt-oss (harmony) exigem `name` em toda mensagem role=tool.
"""
import json
import logging
from dataclasses import dataclass
from uuid import uuid4

from openai import AsyncOpenAI

from app import db
from app.agente import conversa as conversa_mod
from app.agente.ferramentas import FERRAMENTAS, Contexto, executar
from app.agente.prompt_v3 import VERSAO, montar_prompt_v3
from app.config import settings
from app.dividas import carteira
from app.funil import config as funil_config
from app.funil import estado as estado_funil
from app.funil import maquina, sinais

log = logging.getLogger("agente")

cliente_ia = AsyncOpenAI(
    api_key=settings.groq_api_key or "ausente",
    base_url=settings.groq_base_url.rstrip("/"),
)

MSG_FALLBACK = "Desculpe, tive uma instabilidade. Vou pedir ajuda da equipe."


@dataclass
class Resposta:
    texto: str
    transferir_motivo: str | None = None
    acordo: dict | None = None


def _ferramentas_openai() -> list[dict]:
    """Converte o schema interno para tools OpenAI/Groq."""
    saida = []
    for f in FERRAMENTAS:
        nome = (f.get("name") or "").strip()
        if not nome:
            continue
        params = f.get("input_schema") or {"type": "object", "properties": {}}
        if not params.get("properties"):
            params = {**params, "properties": {}}
        saida.append({
            "type": "function",
            "function": {
                "name": nome,
                "description": f.get("description", ""),
                "parameters": params,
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


def _mapa_nomes_ferramentas(hist: list) -> dict[str, str]:
    """tool_call_id -> nome da função, a partir das tool_calls do assistente."""
    nomes: dict[str, str] = {}
    for msg in hist:
        for tc in msg.get("tool_calls") or []:
            if not isinstance(tc, dict):
                continue
            tid = tc.get("id")
            nome = ((tc.get("function") or {}).get("name") or "").strip()
            if tid and nome:
                nomes[tid] = nome
        content = msg.get("content")
        if isinstance(content, list):
            for b in content:
                if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("id") and b.get("name"):
                    nomes[b["id"]] = b["name"]
    return nomes


def _normalizar_historico(hist: list) -> list:
    """Aceita histórico antigo (Anthropic) e o formato OpenAI. Groq gpt-oss exige name no role=tool."""
    nomes = _mapa_nomes_ferramentas(hist)
    saida = []
    for msg in hist:
        role = msg.get("role")
        content = msg.get("content")
        if role == "user" and isinstance(content, str):
            saida.append({"role": "user", "content": content})
        elif role == "assistant" and isinstance(content, str):
            item = {"role": "assistant", "content": content}
            tool_calls = []
            for tc in msg.get("tool_calls") or []:
                if not isinstance(tc, dict):
                    continue
                nome = ((tc.get("function") or {}).get("name") or "").strip()
                if not nome:
                    continue
                tool_calls.append({
                    "id": tc.get("id") or f"call_{uuid4().hex[:24]}",
                    "type": "function",
                    "function": {
                        "name": nome,
                        "arguments": (tc.get("function") or {}).get("arguments") or "{}",
                    },
                })
            if tool_calls:
                item["tool_calls"] = tool_calls
            saida.append(item)
        elif role == "assistant" and isinstance(content, list):
            textos = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") == "text"]
            tool_calls = []
            for b in content:
                if not isinstance(b, dict) or b.get("type") != "tool_use":
                    continue
                nome = (b.get("name") or "").strip()
                if not nome:
                    continue
                tool_calls.append({
                    "id": b.get("id") or f"call_{uuid4().hex[:24]}",
                    "type": "function",
                    "function": {
                        "name": nome,
                        "arguments": json.dumps(b.get("input") or {}, ensure_ascii=False),
                    },
                })
            item = {"role": "assistant", "content": "\n".join(t for t in textos if t) or None}
            if tool_calls:
                item["tool_calls"] = tool_calls
            saida.append(item)
        elif role == "user" and isinstance(content, list):
            for b in content:
                if not isinstance(b, dict) or b.get("type") != "tool_result":
                    continue
                tid = b.get("tool_use_id", "")
                nome = (b.get("name") or nomes.get(tid) or "").strip()
                if not nome:
                    continue
                saida.append({
                    "role": "tool",
                    "tool_call_id": tid,
                    "name": nome,
                    "content": b.get("content", ""),
                })
        elif role == "tool":
            tid = msg.get("tool_call_id", "")
            nome = (msg.get("name") or nomes.get(tid) or "").strip()
            if not nome:
                continue
            saida.append({
                "role": "tool",
                "tool_call_id": tid,
                "name": nome,
                "content": content if isinstance(content, str) else str(content),
            })
        elif role == "system" and isinstance(content, str):
            saida.append({"role": "system", "content": content})
    return saida


def _mensagens_api(prompt: str, hist: list) -> list[dict]:
    return [{"role": "system", "content": prompt}, *_normalizar_historico(_cortar_historico(hist))]


def _nome_cliente(lead_id: int) -> str | None:
    cliente = carteira.cliente_por_lead(lead_id)
    if not cliente or not cliente.nome:
        return None
    return cliente.nome.split()[0]


def _etapa_funil(lead_id: int) -> str | None:
    with db.Sessao() as s:
        reg = s.get(db.LeadAtendido, lead_id)
        if not reg:
            return None
        chave = funil_config.chave_por_status(reg.status_id)
        return funil_config.NOMES.get(chave) if chave else None


def _prompt_atual(lead_id: int, ctx: Contexto, consulta: str) -> str:
    return montar_prompt_v3(
        nome_cliente=_nome_cliente(lead_id),
        identidade_confirmada=bool(ctx.conversa.identidade_verificada),
        diagnostico=ctx.diagnostico,
        etapa=_etapa_funil(lead_id),
        consulta=consulta,
    )


async def responder(lead_id: int, mensagens: list[str]) -> Resposta:
    if not settings.groq_api_key:
        raise RuntimeError("GROQ_API_KEY não configurada")

    texto_cliente = "\n".join(mensagens)
    with db.Sessao() as s:
        conv = s.get(db.Conversa, lead_id) or db.Conversa(
            lead_id=lead_id, historico=[], identidade_verificada=False, tentativas_identidade=0)
        s.add(conv)
        hist = list(conv.historico or [])
        falas = [
            m["content"] for m in hist
            if m.get("role") == "user" and isinstance(m.get("content"), str)
        ]
        falas.extend(mensagens)
        hist.append({"role": "user", "content": texto_cliente})
        estado = estado_funil.carregar(lead_id)
        for texto in mensagens:
            sinal = sinais.sinal_direto(texto)
            if sinal:
                maquina.aplicar_sinal(estado, sinal, texto)
        ctx = Contexto(lead_id, conv, falas, estado)
        log.info("lead %s: prompt=%s", lead_id, VERSAO)
        prompt = _prompt_atual(lead_id, ctx, texto_cliente)

        texto_final = ""
        for _ in range(settings.max_iteracoes_ferramentas):
            prompt = _prompt_atual(lead_id, ctx, texto_cliente)
            r = await cliente_ia.chat.completions.create(
                model=settings.modelo,
                temperature=settings.modelo_temperatura,
                max_tokens=1024,
                messages=_mensagens_api(prompt, hist),
                tools=_ferramentas_openai(),
                parallel_tool_calls=False,  # gpt-oss na Groq não aceita tools em paralelo
            )
            escolha = r.choices[0]
            msg = escolha.message
            texto_final = (msg.content or "").strip()

            assistente: dict = {"role": "assistant", "content": msg.content}
            tool_calls = [
                tc for tc in (msg.tool_calls or [])
                if tc.function and (tc.function.name or "").strip()
            ]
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
                    "name": tc.function.name,
                    "content": resultado,
                })
        else:
            texto_final = texto_final or MSG_FALLBACK
            ctx.transferir_motivo = ctx.transferir_motivo or "agente excedeu o limite de passos"

        async def reescrever(instrucao: str) -> str:
            extra = [*hist, {"role": "user", "content": instrucao}]
            r = await cliente_ia.chat.completions.create(
                model=settings.modelo,
                temperature=settings.modelo_temperatura,
                max_tokens=1024,
                messages=_mensagens_api(prompt, extra),
            )
            return (r.choices[0].message.content or "").strip()

        texto_final = await conversa_mod.revisar_resposta(texto_final or MSG_FALLBACK, reescrever)
        if hist and hist[-1].get("role") == "assistant" and not hist[-1].get("tool_calls"):
            hist[-1]["content"] = texto_final

        conv.historico = _cortar_historico(hist)
        conv.estado_funil = ctx.estado.para_dict()
        conv.diagnostico = dict(ctx.diagnostico)
        conv.atualizada_em = db.agora()
        s.commit()

    return Resposta(texto=texto_final or MSG_FALLBACK,
                    transferir_motivo=ctx.transferir_motivo, acordo=ctx.acordo_fechado)
