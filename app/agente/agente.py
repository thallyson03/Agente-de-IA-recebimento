"""Laço do agente: modelo + ferramentas, com histórico por lead."""
from dataclasses import dataclass

from anthropic import AsyncAnthropic

from app import db
from app.agente.ferramentas import FERRAMENTAS, Contexto, executar
from app.agente.prompt import montar_prompt
from app.config import settings

cliente_ia = AsyncAnthropic(api_key=settings.anthropic_api_key or None)

MSG_FALLBACK = "Desculpe, tive uma instabilidade aqui. Vou pedir para alguém da nossa equipe te ajudar."


@dataclass
class Resposta:
    texto: str
    transferir_motivo: str | None = None
    acordo: dict | None = None


def _cortar_historico(hist: list) -> list:
    """Mantém as últimas N mensagens, começando sempre numa mensagem de texto do cliente."""
    if len(hist) <= settings.historico_max_mensagens:
        return hist
    inicio = len(hist) - settings.historico_max_mensagens
    while inicio < len(hist) and not (hist[inicio]["role"] == "user" and isinstance(hist[inicio]["content"], str)):
        inicio += 1
    return hist[inicio:]


def _blocos(conteudo) -> list[dict]:
    saida = []
    for b in conteudo:
        if b.type == "text":
            saida.append({"type": "text", "text": b.text})
        elif b.type == "tool_use":
            saida.append({"type": "tool_use", "id": b.id, "name": b.name, "input": b.input})
    return saida


async def responder(lead_id: int, mensagens_cliente: list[str]) -> Resposta:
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
            r = await cliente_ia.messages.create(
                model=settings.modelo,
                max_tokens=1024,
                system=prompt,
                tools=FERRAMENTAS,
                messages=_cortar_historico(hist),
            )
            blocos = _blocos(r.content)
            hist.append({"role": "assistant", "content": blocos})
            texto_final = "\n".join(b["text"] for b in blocos if b["type"] == "text").strip()

            if r.stop_reason != "tool_use":
                break
            resultados = []
            for b in blocos:
                if b["type"] == "tool_use":
                    resultados.append({"type": "tool_result", "tool_use_id": b["id"],
                                       "content": await executar(b["name"], b["input"], ctx)})
            hist.append({"role": "user", "content": resultados})
        else:
            texto_final = texto_final or MSG_FALLBACK
            ctx.transferir_motivo = ctx.transferir_motivo or "agente excedeu o limite de passos"

        conv.historico = _cortar_historico(hist)
        conv.atualizada_em = db.agora()
        s.commit()

    return Resposta(texto=texto_final or MSG_FALLBACK,
                    transferir_motivo=ctx.transferir_motivo, acordo=ctx.acordo_fechado)
