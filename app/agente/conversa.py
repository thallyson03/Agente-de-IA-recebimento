"""Travas de conversa: diagnóstico obrigatório antes da proposta e filtro de linguagem.

O prompt orienta; estas funções GARANTEM.
"""
import re

# ---------- 1. Diagnóstico obrigatório ----------

FERRAMENTA_DIAGNOSTICO = {
    "name": "registrar_diagnostico",
    "description": (
        "Registra o que o cliente contou sobre a situação dele. Obrigatório antes de simular "
        "qualquer proposta. Preencha só o que o cliente disse; deixe vazio o que ele não disse."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "motivo_atraso": {"type": "string", "description": "o que o cliente contou sobre o atraso"},
            "preferencia": {"type": "string", "enum": ["a_vista", "parcelado", "nao_informou"]},
            "valor_mensal_possivel": {"type": "number", "description": "quanto cabe por mês, se o cliente disse"},
            "dia_pagamento": {"type": "integer", "description": "dia do mês em que tem dinheiro, se disse"},
            "cliente_nao_sabe_valor": {
                "type": "boolean",
                "description": "true quando o cliente disse que não sabe quanto conseguiria pagar por mês",
            },
            "cliente_pediu_proposta_direto": {
                "type": "boolean",
                "description": "true só se o cliente pediu explicitamente para ver a proposta sem responder perguntas",
            },
        },
        "required": ["preferencia"],
    },
}


def diagnostico_suficiente(d: dict | None) -> tuple[bool, str]:
    """A proposta só é liberada se o cliente contou o suficiente para ela caber no bolso dele."""
    if not d:
        return False, "Antes de propor, entenda a situação do cliente e use registrar_diagnostico."
    # Uma informação útil já basta. O diagnóstico não é um questionário.
    if (d.get("motivo_atraso") or d.get("dia_pagamento") or d.get("cliente_pediu_proposta_direto")
            or d.get("preferencia") == "a_vista" or d.get("valor_mensal_possivel")
            or d.get("cliente_nao_sabe_valor")):
        return True, ""
    return False, ("Ainda falta entender um pouco a situação: o que aconteceu, quanto cabe por mês, "
                   "o dia em que costuma ter dinheiro, ou se prefere pagar à vista.")


def guardar_simulacao(estado_conversa: dict) -> dict | None:
    """Chame no início do simular_acordo. Retorna um erro para a IA se a proposta não pode sair ainda."""
    if not estado_conversa.get("identidade_confirmada"):
        return {"ok": False, "erro": "Confirme a identidade antes."}
    ok, motivo = diagnostico_suficiente(estado_conversa.get("diagnostico"))
    return None if ok else {"ok": False, "erro": motivo}


def mesclar_diagnostico(atual: dict | None, novo: dict) -> dict:
    base = dict(atual or {})
    for chave, valor in (novo or {}).items():
        if valor is None or valor == "":
            continue
        base[chave] = valor
    return base


# ---------- 2. Filtro de linguagem ----------

TERMOS_PROIBIDOS = [
    "simulador", "limite", "limites", "política", "politica", "ferramenta",
    "valor atualizado", "aguardando sua resposta", "registrar_", "verificar_identidade",
    "simular_acordo", "fechar_acordo", "sistema",
]

_RE_PARENTESES_INTERNOS = re.compile(r"\((?:[^()]*?(?:aguardando|resposta|sistema|máximo|maximo)[^()]*)\)",
                                     re.IGNORECASE)
_RE_MARCADOR_LISTA = re.compile(r"^\s*(?:[-*•・]|\d+[.)])\s+", re.MULTILINE)
_RE_NEGRITO = re.compile(r"\*\*(.+?)\*\*|__(.+?)__")
_RE_ESPACOS = re.compile(r"[ \t]+")


def limpar(texto: str) -> str:
    """Correções seguras de formatação, sem mudar o sentido."""
    t = _RE_PARENTESES_INTERNOS.sub("", texto or "")
    t = _RE_NEGRITO.sub(lambda m: m.group(1) or m.group(2), t)
    t = _RE_MARCADOR_LISTA.sub("", t)
    t = re.sub(r"(\d)\s+%", r"\1%", t)            # "10 %" -> "10%"
    t = _RE_ESPACOS.sub(" ", t)
    t = re.sub(r"\n{3,}", "\n\n", t)
    return t.strip()


def problemas(texto: str) -> list[str]:
    baixo = (texto or "").lower()
    return [p for p in TERMOS_PROIBIDOS if p in baixo]


INSTRUCAO_REESCRITA = (
    "Reescreva sua última mensagem para o cliente sem mudar valores, datas ou o sentido, "
    "de forma natural e curta, como uma pessoa no WhatsApp. Não use estas palavras: {termos}. "
    "Responda só com a mensagem reescrita."
)


async def revisar_resposta(texto: str, reescrever) -> str:
    """Limpa a resposta; se ainda tiver termos internos, pede UMA reescrita ao modelo.

    `reescrever` é uma função async que recebe a instrução e devolve o novo texto
    (ex.: uma chamada extra ao modelo com o histórico + a instrução).
    """
    t = limpar(texto)
    achados = problemas(t)
    if not achados:
        return t
    novo = limpar(await reescrever(INSTRUCAO_REESCRITA.format(termos=", ".join(achados))))
    return novo if novo and len(problemas(novo)) < len(achados) else t


# ---------- 3. Texto fixo da proposta (a IA copia, não reescreve) ----------

def _brl(v: float) -> str:
    return "R$ " + f"{v:,.2f}".replace(",", "X").replace(".", ",").replace("X", ".")


def _data(iso: str) -> str:
    a, m, d = iso.split("-")
    return f"{d}/{m}"


def texto_proposta(p: dict) -> str:
    """Monta a frase da proposta a partir do resultado do simular_acordo.

    Semântica do regras.py atual: 'parcelas' = entrada + (parcelas - 1) mensais.
    Se a regra de negócio mudar, ajuste só aqui.
    """
    total, n = p["valor_acordo"], int(p["parcelas"])
    venc = _data(p["primeiro_vencimento"])
    if n <= 1:
        return f"pagamento único de {_brl(total)} até {venc}"
    restantes = n - 1
    mensais = "parcela mensal" if restantes == 1 else "parcelas mensais"
    return (f"entrada de {_brl(p['entrada'])} até {venc} + {restantes} {mensais} de "
            f"{_brl(p['valor_parcela'])}, total de {_brl(total)}")
