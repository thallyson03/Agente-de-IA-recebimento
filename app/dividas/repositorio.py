"""Ponte com o sistema onde as dívidas e acordos realmente vivem (core de cobrança).

Tudo aqui é STUB com dados de exemplo. Substitua pelas consultas reais
(banco do sistema de crédito, API interna, planilha, etc.).
"""
from dataclasses import dataclass
from uuid import uuid4


@dataclass
class Divida:
    contrato: str
    descricao: str
    valor_original: float
    valor_atualizado: float     # com juros e multa, calculado pelo seu sistema
    dias_atraso: int
    vencimento_original: str


async def verificar_identidade(lead_id: int, cpf_informado: str) -> bool:
    """Compara o CPF informado pelo cliente com o do cadastro do devedor.

    Nunca revele dados da dívida antes disso: o número pode não ser do devedor.
    """
    cpf = "".join(ch for ch in cpf_informado if ch.isdigit())
    return cpf == "12345678909"  # STUB


async def buscar_dividas(lead_id: int) -> list[Divida]:
    return [  # STUB
        Divida("CT-0001", "Empréstimo pessoal", 1200.00, 1530.40, 95, "2026-09-12"),
    ]


async def registrar_acordo(lead_id: int, proposta: dict) -> dict:
    """Grava o acordo no sistema de cobrança e devolve o id e o meio de pagamento."""
    return {  # STUB
        "acordo_id": f"AC-{uuid4().hex[:8].upper()}",
        "pix_copia_e_cola": "00020126...STUB",
        "boleto_url": None,
    }
