"""Ponte com a carteira de cobrança.

Com a base importada, identidade e dívidas saem do banco.
Sem base, permanece o exemplo local para desenvolvimento.
"""
import logging
from dataclasses import dataclass
from uuid import uuid4

from app.dividas import carteira
from app.kommo.cliente import kommo

log = logging.getLogger("carteira")


@dataclass
class Divida:
    contrato: str
    descricao: str
    valor_original: float
    valor_atualizado: float     # com juros e multa, calculado pelo seu sistema
    dias_atraso: int
    vencimento_original: str


async def vincular_lead(lead_id: int) -> bool:
    """Liga o lead da Kommo ao cliente da carteira pelo telefone. Sem carteira, não bloqueia."""
    if not carteira.carteira_ativa():
        return True
    if carteira.cliente_por_lead(lead_id):
        return True
    try:
        telefones = await kommo.telefones_do_lead(lead_id)
    except Exception:
        log.exception("lead %s: falha ao ler o telefone do contato na Kommo", lead_id)
        return False
    return carteira.vincular_por_telefones(lead_id, telefones) is not None


async def verificar_identidade(lead_id: int, cpf_informado: str) -> bool:
    """Compara o CPF informado pelo cliente com o do cadastro do devedor.

    Nunca revele dados da dívida antes disso: o número pode não ser do devedor.
    """
    cpf = carteira.normalizar_cpf(cpf_informado)
    if carteira.carteira_ativa():
        if not await vincular_lead(lead_id):
            return False
        cliente = carteira.cliente_por_lead(lead_id)
        return bool(cliente and cliente.cpf == cpf)
    return cpf == "12345678909"


async def buscar_dividas(lead_id: int) -> list[Divida]:
    if carteira.carteira_ativa():
        if not await vincular_lead(lead_id):
            return []
        cliente = carteira.cliente_por_lead(lead_id)
        if not cliente:
            return []
        return [
            Divida(
                d.contrato, d.descricao, d.valor_original, d.valor_atualizado,
                d.dias_atraso, d.vencimento_original,
            )
            for d in carteira.dividas_do_cpf(cliente.cpf)
        ]
    return [
        Divida("CT-0001", "Empréstimo pessoal", 1200.00, 1530.40, 95, "2026-09-12"),
    ]


async def registrar_acordo(lead_id: int, proposta: dict) -> dict:
    """Grava o acordo no sistema de cobrança e devolve o id e o meio de pagamento."""
    return {  # STUB
        "acordo_id": f"AC-{uuid4().hex[:8].upper()}",
        "pix_copia_e_cola": "00020126...STUB",
        "boleto_url": None,
    }
