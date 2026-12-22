"""Configuração do Funil de vendas (Recebimento).

Os status_id vêm das settings (ETAPA_<NOME>=123456). Descubra com GET /api/v4/leads/pipelines.
"""
from app.config import settings

NOMES = {
    "intencao_regularizar":    "Intenção de regularizar",
    "identificacao_interesse": "Identificação de interesse/proposta",
    "em_contrato":             "Em contrato",
    "negociacao_acordada":     "Negociação acordada",
    "perdido":                 "Perdido",
}

# Ordem de avanço: o agente só move para frente (exceto 'perdido').
ORDEM = ["intencao_regularizar", "identificacao_interesse", "em_contrato", "negociacao_acordada"]

# Colunas em que o AGENTE pode mover o lead. Fora delas (vencimento, cobrança,
# colunas movidas pela equipe) o agente nunca mexe na coluna.
ORIGENS_DO_AGENTE = {"intencao_regularizar", "identificacao_interesse", "em_contrato"}


def pipeline_id() -> int:
    return int(settings.pipeline_id or 0)


def etapas() -> dict[str, int]:
    return {
        "intencao_regularizar":    int(settings.etapa_intencao_regularizar or 0),
        "identificacao_interesse": int(settings.etapa_identificacao_interesse or 0),
        "em_contrato":             int(settings.etapa_em_contrato or 0),
        "negociacao_acordada":     int(settings.etapa_negociacao_acordada or 0),
        "perdido":                 143,   # status de sistema da Kommo ("Venda perdida")
    }


def configurado() -> bool:
    ids = etapas()
    return all(ids[chave] for chave in ORDEM)


def chave_por_status(status_id: int | None) -> str | None:
    for chave, sid in etapas().items():
        if sid and sid == status_id:
            return chave
    return None
