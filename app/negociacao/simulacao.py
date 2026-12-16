"""Simulação de negociação. A IA pede; quem devolve os números é um provedor.

`local` usa as faixas de `regras.py` (funciona agora, para desenvolver o agente).
`api` será a API do sistema da empresa. Ela ainda não existe: o cliente não
chuta caminho, payload nem valor. Se for selecionado, a ferramenta falha e a
IA transfere, em vez de apresentar um acordo calculado por conta própria.
"""
from typing import Protocol

from app.config import settings
from app.dividas.repositorio import Divida
from app.negociacao import regras


class SimulacaoIndisponivel(Exception):
    """A simulação oficial não pôde ser feita. Não há número substituto."""


class Simulador(Protocol):
    async def limites(self, lead_id: int, divida: Divida) -> dict: ...

    async def simular(
        self,
        lead_id: int,
        divida: Divida,
        desconto_percentual: float,
        parcelas: int,
        primeiro_vencimento: str | None = None,
    ) -> dict: ...


class SimuladorLocal:
    """Provedor provisório: a política em código, até a API da empresa existir."""

    async def limites(self, lead_id: int, divida: Divida) -> dict:
        del lead_id
        return regras.limites(divida)

    async def simular(
        self,
        lead_id: int,
        divida: Divida,
        desconto_percentual: float,
        parcelas: int,
        primeiro_vencimento: str | None = None,
    ) -> dict:
        del lead_id
        return regras.simular(divida, desconto_percentual, parcelas, primeiro_vencimento)


class SimuladorApi:
    """Cliente da API de simulação da empresa.

    Quando o contrato HTTP existir, a integração entra só em `_chamar`.
    Este módulo não devolve desconto, parcela nem valor de acordo.
    """

    def __init__(self, base_url: str):
        self.base_url = base_url.strip().rstrip("/")

    async def _chamar(self, operacao: str, pedido: dict) -> dict:
        """Único lugar que falará com a API. Ainda sem contrato HTTP.

        `pedido` está no formato interno do agente. A tradução para o JSON
        da empresa, e a volta para `{'ok': True, ...}` ou `{'ok': False, 'erro', 'limites'}`,
        entram aqui quando a API existir. Se a empresa devolver um id de
        simulação, inclua `referencia_externa` no retorno com ok.
        """
        del operacao, pedido
        if not self.base_url:
            raise SimulacaoIndisponivel(
                "simulação indisponível: a API da empresa ainda não está configurada"
            )
        raise SimulacaoIndisponivel(
            "simulação indisponível: a API da empresa ainda não está integrada"
        )

    async def limites(self, lead_id: int, divida: Divida) -> dict:
        return await self._chamar(
            "limites",
            {"lead_id": lead_id, "contrato": divida.contrato},
        )

    async def simular(
        self,
        lead_id: int,
        divida: Divida,
        desconto_percentual: float,
        parcelas: int,
        primeiro_vencimento: str | None = None,
    ) -> dict:
        return await self._chamar(
            "simular",
            {
                "lead_id": lead_id,
                "contrato": divida.contrato,
                "desconto_percentual": desconto_percentual,
                "parcelas": parcelas,
                "primeiro_vencimento": primeiro_vencimento,
            },
        )


def obter_simulador() -> Simulador:
    provedor = settings.simulacao_provedor.strip().lower()
    if provedor == "local":
        return SimuladorLocal()
    if provedor == "api":
        return SimuladorApi(settings.simulacao_api_url)
    raise SimulacaoIndisponivel(f"provedor de simulação desconhecido: {provedor}")
