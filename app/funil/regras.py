"""Regras de movimentação: o momento exato de cada mudança de coluna.

A coluna é CONSEQUÊNCIA do estado comprovado da conversa, não uma escolha livre da IA.
Cada regra diz: "quando o estado satisfaz X, o lead deve estar na coluna Y".
"""
from dataclasses import dataclass, field


@dataclass
class EstadoFunil:
    """O que já foi comprovado para o lead. Só o código liga essas flags."""
    identidade_confirmada: bool = False   # verificar_identidade retornou ok
    interesse_confirmado: bool = False    # sinal 'interesse' com evidência, botão "Quero negociar" ou simulação feita
    acordo_aceito: bool = False           # fechar_acordo retornou ok
    contrato_assinado: bool = False       # sistema de contratos/assinatura confirmou a assinatura
    recusa_explicita: bool = False        # sinal 'recusa' com evidência
    evidencias: dict = field(default_factory=dict)   # motivo/trecho de cada flag (vai para a nota)

    def para_dict(self) -> dict:
        return {
            "identidade_confirmada": self.identidade_confirmada,
            "interesse_confirmado": self.interesse_confirmado,
            "acordo_aceito": self.acordo_aceito,
            "contrato_assinado": self.contrato_assinado,
            "recusa_explicita": self.recusa_explicita,
            "evidencias": dict(self.evidencias or {}),
        }

    @classmethod
    def de_dict(cls, dados: dict | None) -> "EstadoFunil":
        dados = dados or {}
        return cls(
            identidade_confirmada=bool(dados.get("identidade_confirmada")),
            interesse_confirmado=bool(dados.get("interesse_confirmado")),
            acordo_aceito=bool(dados.get("acordo_aceito")),
            contrato_assinado=bool(dados.get("contrato_assinado")),
            recusa_explicita=bool(dados.get("recusa_explicita")),
            evidencias=dict(dados.get("evidencias") or {}),
        )


@dataclass(frozen=True)
class Regra:
    destino: str
    descricao: str          # critério em português (vai na nota do lead)

    def satisfeita(self, e: EstadoFunil) -> bool:
        raise NotImplementedError


class _Recusa(Regra):
    def satisfeita(self, e): return e.recusa_explicita and not e.acordo_aceito


class _ContratoAssinado(Regra):
    def satisfeita(self, e): return e.acordo_aceito and e.contrato_assinado


class _AcordoAceito(Regra):
    def satisfeita(self, e): return e.acordo_aceito


class _Interesse(Regra):
    def satisfeita(self, e): return e.identidade_confirmada and e.interesse_confirmado


# Avaliadas em ordem: a primeira satisfeita define a coluna-alvo.
REGRAS: list[Regra] = [
    _Recusa("perdido", "cliente recusou explicitamente a negociação"),
    _ContratoAssinado("negociacao_acordada", "contrato do acordo assinado pelo cliente"),
    _AcordoAceito("em_contrato", "cliente aceitou a proposta; contrato aguardando assinatura"),
    _Interesse("identificacao_interesse", "identidade confirmada e interesse em negociar identificado"),
]


def coluna_alvo(estado: EstadoFunil) -> tuple[str | None, str]:
    for r in REGRAS:
        if r.satisfeita(estado):
            return r.destino, r.descricao
    return None, ""
