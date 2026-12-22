"""Sinais que a IA pode registrar sobre a conversa, sempre com evidência.

A IA não move o lead. Ela informa um sinal (ex.: 'interesse') e cita o trecho
da mensagem do cliente que comprova. O código confere se o trecho existe de verdade
nas mensagens do cliente antes de aceitar.
"""
import re
import unicodedata

SINAIS_VALIDOS = {"interesse", "recusa"}

# Respostas de botão/mensagens que já comprovam o sinal sem depender da IA
GATILHOS_DIRETOS = {
    "interesse": ["quero negociar", "quero regularizar", "quero pagar", "tenho interesse"],
    "recusa": ["nao tenho interesse", "parem de mandar", "nao quero negociar", "nao me mande mais"],
}

FERRAMENTA_REGISTRAR_SINAL = {
    "name": "registrar_sinal",
    "description": (
        "Registra um sinal comprovado da conversa. Use 'interesse' quando o cliente demonstrar "
        "que quer negociar/regularizar (pediu valores, aceitou ver proposta, disse que quer pagar). "
        "Use 'recusa' apenas quando o cliente disser claramente que não quer negociar. "
        "Em 'evidencia', copie literalmente o trecho da mensagem do CLIENTE que comprova o sinal."
    ),
    "input_schema": {
        "type": "object",
        "properties": {
            "sinal": {"type": "string", "enum": sorted(SINAIS_VALIDOS)},
            "evidencia": {"type": "string", "description": "trecho literal da mensagem do cliente"},
        },
        "required": ["sinal", "evidencia"],
    },
}


def normalizar(texto: str) -> str:
    t = unicodedata.normalize("NFKD", texto or "").encode("ascii", "ignore").decode().lower()
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", t)).strip()


def evidencia_valida(evidencia: str, mensagens_cliente: list[str]) -> bool:
    ev = normalizar(evidencia)
    if len(ev) < 2:
        return False
    return any(ev in normalizar(m) for m in mensagens_cliente)


def sinal_direto(mensagem: str) -> str | None:
    """Detecta sinal sem IA (botões do template e frases inequívocas)."""
    m = normalizar(mensagem)
    # recusa primeiro: "nao tenho interesse" contém "tenho interesse"
    for sinal in ("recusa", "interesse"):
        frases = GATILHOS_DIRETOS[sinal]
        if any(f in m for f in frases):
            return sinal
    return None
