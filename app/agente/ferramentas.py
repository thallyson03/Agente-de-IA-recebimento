"""Ferramentas que a IA pode usar. O lead_id vem do contexto da conversa, nunca da IA."""
import json
from uuid import uuid4

from app import db
from app.diretrizes.consulta import consultar as consultar_diretrizes
from app.agente import conversa as conversa_mod
from app.dividas import repositorio
from app.funil import maquina, sinais
from app.funil.regras import EstadoFunil
from app.negociacao.simulacao import SimulacaoIndisponivel, obter_simulador

_CAMPOS_PROPOSTA = (
    "contrato", "valor_atualizado", "desconto_percentual", "valor_acordo",
    "entrada", "parcelas", "valor_parcela", "primeiro_vencimento",
)

FERRAMENTAS = [
    {
        "name": "verificar_identidade",
        "description": "Confere se o CPF informado pelo cliente corresponde ao titular da dívida.",
        "input_schema": {
            "type": "object",
            "properties": {"cpf": {"type": "string", "description": "CPF informado pelo cliente"}},
            "required": ["cpf"],
        },
    },
    {
        "name": "consultar_dividas",
        "description": "Lista os contratos em atraso do cliente e os limites que o simulador aceita. "
                       "Só funciona após identidade verificada.",
        "input_schema": {"type": "object", "properties": {}},
    },
    {
        "name": "simular_acordo",
        "description": "Pede a simulação oficial de um acordo. Retorna proposta_id e os valores "
                       "devolvidos pelo simulador, ou o motivo da recusa com os limites. "
                       "Não calcule valores por conta própria.",
        "input_schema": {
            "type": "object",
            "properties": {
                "contrato": {"type": "string"},
                "desconto_percentual": {"type": "number", "description": "0 a 100"},
                "parcelas": {"type": "integer", "description": "1 = à vista"},
                "primeiro_vencimento": {"type": "string", "description": "AAAA-MM-DD (opcional)"},
            },
            "required": ["contrato", "desconto_percentual", "parcelas"],
        },
    },
    {
        "name": "fechar_acordo",
        "description": "Registra o acordo de uma proposta simulada que o cliente confirmou explicitamente. "
                       "Retorna os dados de pagamento.",
        "input_schema": {
            "type": "object",
            "properties": {"proposta_id": {"type": "string"}},
            "required": ["proposta_id"],
        },
    },
    {
        "name": "consultar_diretrizes",
        "description": "Busca no banco os trechos vigentes de normas e diretrizes de condução. "
                       "Use antes de orientar conduta, prazo, tom ou o que pode ser dito. "
                       "Afirme somente o texto devolvido. Se o aviso disser que não há trecho, não invente.",
        "input_schema": {
            "type": "object",
            "properties": {
                "consulta": {"type": "string", "description": "O que o cliente perguntou ou a regra que você precisa conferir"},
            },
            "required": ["consulta"],
        },
    },
    {
        "name": "transferir_para_humano",
        "description": "Passa o atendimento para um atendente da equipe.",
        "input_schema": {
            "type": "object",
            "properties": {"motivo": {"type": "string"}},
            "required": ["motivo"],
        },
    },
    sinais.FERRAMENTA_REGISTRAR_SINAL,
    conversa_mod.FERRAMENTA_DIAGNOSTICO,
]


class Contexto:
    """Estado de um turno: quem é o lead e o que as ferramentas decidiram."""

    def __init__(self, lead_id: int, conversa: db.Conversa, mensagens_cliente: list[str] | None = None,
                 estado: EstadoFunil | None = None):
        self.lead_id = lead_id
        self.conversa = conversa
        self.mensagens_cliente = list(mensagens_cliente or [])
        self.estado = estado or EstadoFunil.de_dict(getattr(conversa, "estado_funil", None))
        if conversa.identidade_verificada:
            self.estado.identidade_confirmada = True
        self.diagnostico = dict(getattr(conversa, "diagnostico", None) or {})
        self.transferir_motivo: str | None = None
        self.acordo_fechado: dict | None = None


async def executar(nome: str, entrada: dict, ctx: Contexto) -> str:
    try:
        resultado = await _executar(nome, entrada, ctx)
    except Exception as e:  # a IA recebe o erro e decide (ex.: transferir)
        resultado = {"ok": False, "erro": f"falha interna: {e.__class__.__name__}"}
    maquina.aplicar_ferramenta(ctx.estado, nome, resultado)
    return json.dumps(resultado, ensure_ascii=False, default=str)


async def _executar(nome: str, entrada: dict, ctx: Contexto) -> dict:
    conv = ctx.conversa

    if nome == "verificar_identidade":
        conv.tentativas_identidade = conv.tentativas_identidade or 0
        if conv.tentativas_identidade >= 3:
            return {"ok": False, "erro": "limite de tentativas atingido; transfira para um atendente"}
        ok = await repositorio.verificar_identidade(ctx.lead_id, entrada["cpf"])
        conv.tentativas_identidade += 0 if ok else 1
        conv.identidade_verificada = bool(conv.identidade_verificada) or ok
        return {"ok": ok}

    if nome == "consultar_diretrizes":
        return consultar_diretrizes(entrada.get("consulta", ""))

    if nome == "transferir_para_humano":
        ctx.transferir_motivo = entrada.get("motivo", "")
        return {"ok": True}

    if nome == "registrar_diagnostico":
        if not conv.identidade_verificada:
            return {"ok": False, "erro": "identidade não verificada"}
        ctx.diagnostico = conversa_mod.mesclar_diagnostico(ctx.diagnostico, entrada)
        conv.diagnostico = dict(ctx.diagnostico)
        return {"ok": True}

    if nome == "registrar_sinal":
        sinal = str(entrada.get("sinal") or "")
        evidencia = str(entrada.get("evidencia") or "")
        if sinal in sinais.SINAIS_VALIDOS and sinais.evidencia_valida(evidencia, ctx.mensagens_cliente):
            maquina.aplicar_sinal(ctx.estado, sinal, evidencia)
            return {"ok": True}
        return {"ok": False, "erro": "evidência não encontrada nas mensagens do cliente"}

    if not conv.identidade_verificada:
        return {"ok": False, "erro": "identidade não verificada"}

    if nome == "consultar_dividas":
        dividas = await repositorio.buscar_dividas(ctx.lead_id)
        simulador = obter_simulador()
        try:
            itens = []
            for d in dividas:
                itens.append({**d.__dict__, "limites": await simulador.limites(ctx.lead_id, d)})
        except SimulacaoIndisponivel as e:
            return {"ok": False, "erro": str(e)}
        return {"ok": True, "dividas": itens}

    if nome == "simular_acordo":
        erro = conversa_mod.guardar_simulacao({
            "identidade_confirmada": bool(conv.identidade_verificada),
            "diagnostico": ctx.diagnostico,
        })
        if erro:
            return erro
        dividas = {d.contrato: d for d in await repositorio.buscar_dividas(ctx.lead_id)}
        divida = dividas.get(entrada["contrato"])
        if not divida:
            return {"ok": False, "erro": "contrato não encontrado"}
        try:
            r = await obter_simulador().simular(
                ctx.lead_id, divida, float(entrada["desconto_percentual"]),
                int(entrada["parcelas"]), entrada.get("primeiro_vencimento"),
            )
        except SimulacaoIndisponivel as e:
            return {"ok": False, "erro": str(e)}
        if r["ok"]:
            pid = str(uuid4())
            with db.Sessao() as s:
                s.add(db.Proposta(
                    id=pid,
                    lead_id=ctx.lead_id,
                    referencia_externa=r.get("referencia_externa"),
                    **{k: r[k] for k in _CAMPOS_PROPOSTA},
                ))
                s.commit()
            r["proposta_id"] = pid
            r["texto_proposta"] = conversa_mod.texto_proposta(r)
        return r

    if nome == "fechar_acordo":
        with db.Sessao() as s:
            p = s.get(db.Proposta, entrada["proposta_id"])
            if not p or p.lead_id != ctx.lead_id or p.status != "simulada":
                return {"ok": False, "erro": "proposta inválida ou já utilizada"}
            dados = {c: getattr(p, c) for c in (
                "contrato", "valor_acordo", "entrada", "parcelas", "valor_parcela", "primeiro_vencimento")}
            dados["referencia_externa"] = p.referencia_externa
            pagamento = await repositorio.registrar_acordo(ctx.lead_id, dados)
            p.status = "fechada"
            s.add(db.Acordo(id=pagamento["acordo_id"], proposta_id=p.id, lead_id=ctx.lead_id,
                            dados={**dados, **pagamento}))
            s.commit()
        ctx.acordo_fechado = {**dados, **pagamento}
        return {"ok": True, **pagamento, **dados}

    return {"ok": False, "erro": f"ferramenta desconhecida: {nome}"}
