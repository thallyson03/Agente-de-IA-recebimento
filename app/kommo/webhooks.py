"""Leitura dos webhooks da Kommo.

A Kommo envia x-www-form-urlencoded com chaves "achatadas", por exemplo:
    message[add][0][text]=Oi
    leads[status][0][id]=123
⚠️ Confira os nomes exatos no primeiro teste (registre o corpo bruto em log) e ajuste aqui.
"""
from dataclasses import dataclass, field


def _primeiro(form: dict, prefixo: str) -> dict[str, str]:
    """Extrai os campos de prefixo[0][campo] -> {campo: valor}."""
    saida = {}
    base = f"{prefixo}[0]["
    for chave, valor in form.items():
        if chave.startswith(base) and chave.endswith("]") and chave.count("[") == prefixo.count("[") + 2:
            saida[chave[len(base):-1]] = valor
    return saida


@dataclass
class MensagemRecebida:
    msg_id: str
    texto: str
    lead_id: int | None
    origem: str
    entrada: bool
    criada_em: str = ""
    tipo: str = "text"
    anexo_tipo: str = ""
    anexo_link: str = ""
    anexo_nome: str = ""
    campos: list[str] = field(default_factory=list)


def ler_mensagem(form: dict) -> MensagemRecebida | None:
    m = _primeiro(form, "message[add]")
    if not m:
        return None
    base = "message[add][0]["
    anexo = {
        chave[len(base + "attachment]["):-1]: valor
        for chave, valor in form.items()
        if chave.startswith(base + "attachment][") and chave.endswith("]")
    }
    tipo_entidade = m.get("entity_type") or m.get("element_type") or ""
    lead_id = None
    if tipo_entidade in ("lead", "leads", "2") and m.get("entity_id"):
        lead_id = int(m["entity_id"])
    return MensagemRecebida(
        msg_id=m.get("id") or f"{m.get('talk_id')}-{m.get('created_at')}",
        texto=m.get("text", "").strip(),
        lead_id=lead_id,
        origem=m.get("origin", ""),
        entrada=m.get("type", "incoming") == "incoming",
        criada_em=m.get("created_at", ""),
        tipo=m.get("message_type") or "text",
        anexo_tipo=anexo.get("type", ""),
        anexo_link=anexo.get("link", ""),
        anexo_nome=anexo.get("file_name", ""),
        campos=sorted(k[len(base):].replace("][", ".").rstrip("]") for k in form if k.startswith(base)),
    )


@dataclass
class MudancaEtapa:
    lead_id: int
    pipeline_id: int
    status_id: int


def ler_etapas(form: dict) -> list[MudancaEtapa]:
    """Aceita os eventos 'lead adicionado' e 'mudança de etapa'."""
    eventos = []
    for prefixo in ("leads[status]", "leads[add]"):
        i = 0
        while f"{prefixo}[{i}][id]" in form:
            eventos.append(MudancaEtapa(
                lead_id=int(form[f"{prefixo}[{i}][id]"]),
                pipeline_id=int(form.get(f"{prefixo}[{i}][pipeline_id]", 0)),
                status_id=int(form.get(f"{prefixo}[{i}][status_id]", 0)),
            ))
            i += 1
    return eventos
