"""Motor de movimentação: compara a coluna atual com a coluna-alvo e move quando deve.

Uso (no orquestrador, DEPOIS de enviar a resposta ao cliente):
    estado = carregar_estado(lead_id)
    ... ferramentas e sinais atualizam o estado ...
    salvar_estado(lead_id, estado)
    await avaliar_e_mover(lead_id, estado, status_atual, kommo)
"""
import logging
from dataclasses import dataclass

from app.funil import config
from app.funil.regras import EstadoFunil, coluna_alvo

log = logging.getLogger("funil")


@dataclass
class Resultado:
    movido: bool
    origem: str | None
    destino: str | None
    motivo: str


def decidir(estado: EstadoFunil, status_atual: int | None) -> Resultado:
    """Decisão pura (sem rede): testável e auditável."""
    origem = config.chave_por_status(status_atual)
    destino, descricao = coluna_alvo(estado)

    if not destino:
        return Resultado(False, origem, None, "nenhuma regra satisfeita")
    if origem not in config.ORIGENS_DO_AGENTE:
        return Resultado(False, origem, destino, "coluna atual não é controlada pelo agente")
    if destino == origem:
        return Resultado(False, origem, destino, "lead já está na coluna correta")
    if destino != "perdido" and config.ORDEM.index(destino) < config.ORDEM.index(origem):
        return Resultado(False, origem, destino, "o agente não move o lead para trás")
    if not config.etapas().get(destino):
        return Resultado(False, origem, destino, f"status_id de '{destino}' não configurado")
    return Resultado(True, origem, destino, descricao)


async def avaliar_e_mover(lead_id: int, estado: EstadoFunil, status_atual: int | None, kommo) -> Resultado:
    r = decidir(estado, status_atual)
    if not r.movido:
        log.info("lead %s: sem movimentação (%s)", lead_id, r.motivo)
        return r

    status_destino = config.etapas()[r.destino]
    await kommo.mover_etapa(lead_id, status_destino, config.pipeline_id() or None)

    provas = "; ".join(f"{k}: {v}" for k, v in estado.evidencias.items())
    await kommo.nota(lead_id, (
        f"Agente IA moveu de '{config.NOMES.get(r.origem, r.origem)}' para "
        f"'{config.NOMES[r.destino]}'. Critério: {r.motivo}." + (f" Evidências: {provas}" if provas else "")
    ))
    log.info("lead %s: %s -> %s (%s)", lead_id, r.origem, r.destino, r.motivo)
    return r


# ---------- atualização do estado a partir dos eventos ----------

def aplicar_ferramenta(estado: EstadoFunil, nome: str, resultado: dict) -> None:
    """Chame após cada ferramenta executada com o resultado (dict)."""
    if not resultado.get("ok"):
        return
    if nome == "verificar_identidade":
        estado.identidade_confirmada = True
        estado.evidencias["identidade"] = "CPF conferido"
    elif nome == "simular_acordo":
        estado.interesse_confirmado = True
        estado.evidencias.setdefault("interesse", "cliente pediu simulação de acordo")
    elif nome == "fechar_acordo":
        estado.acordo_aceito = True
        estado.evidencias["acordo"] = f"acordo {resultado.get('acordo_id', '')} registrado, contrato enviado"


def aplicar_sinal(estado: EstadoFunil, sinal: str, evidencia: str) -> None:
    if sinal == "interesse":
        estado.interesse_confirmado = True
        estado.evidencias["interesse"] = f'"{evidencia}"'
    elif sinal == "recusa":
        estado.recusa_explicita = True
        estado.evidencias["recusa"] = f'"{evidencia}"'


def aplicar_contrato_assinado(estado: EstadoFunil, origem: str = "sistema de assinatura") -> None:
    """Chamado pelo endpoint que recebe a confirmação de assinatura (plataforma de assinatura
    ou sistema de contratos). A palavra do cliente ("já assinei") NÃO basta para mover."""
    estado.contrato_assinado = True
    estado.evidencias["contrato"] = f"assinatura confirmada por {origem}"
