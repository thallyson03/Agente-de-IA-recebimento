"""Política de negociação usada pelo simulador local, não pelo prompt.

Enquanto a API da empresa não existe, `SimuladorLocal` calcula por aqui.
Ajuste as faixas com a área de cobrança. A IA não chama este módulo direto.
"""
from dataclasses import dataclass
from datetime import date, timedelta

from app.dividas.repositorio import Divida


@dataclass(frozen=True)
class Faixa:
    dias_min: int
    dias_max: int
    desconto_max: float   # sobre o valor atualizado (0.25 = 25%)
    parcelas_max: int


POLITICA = [
    Faixa(1, 30, 0.00, 3),
    Faixa(31, 90, 0.10, 6),
    Faixa(91, 180, 0.25, 10),
    Faixa(181, 10**6, 0.40, 12),
]
PARCELA_MINIMA = 50.00
ENTRADA_MINIMA_PCT = 0.10     # exigida quando parcelado
PRIMEIRO_VENCIMENTO_MAX_DIAS = 10


def faixa_da(dias_atraso: int) -> Faixa:
    for f in POLITICA:
        if f.dias_min <= dias_atraso <= f.dias_max:
            return f
    return POLITICA[0]


def limites(divida: Divida) -> dict:
    f = faixa_da(divida.dias_atraso)
    return {
        "contrato": divida.contrato,
        "valor_atualizado": divida.valor_atualizado,
        "desconto_maximo_percentual": round(f.desconto_max * 100, 1),
        "parcelas_maximas": f.parcelas_max,
        "parcela_minima": PARCELA_MINIMA,
        "entrada_minima_percentual_se_parcelado": ENTRADA_MINIMA_PCT * 100,
        "primeiro_vencimento_ate": (date.today() + timedelta(days=PRIMEIRO_VENCIMENTO_MAX_DIAS)).isoformat(),
    }


def simular(divida: Divida, desconto_percentual: float, parcelas: int,
            primeiro_vencimento: str | None = None) -> dict:
    """Retorna {'ok': True, ...valores} ou {'ok': False, 'erro': ..., 'limites': ...}."""
    f = faixa_da(divida.dias_atraso)
    lim = limites(divida)
    desconto = desconto_percentual / 100

    if desconto < 0 or desconto > f.desconto_max + 1e-9:
        return {"ok": False, "erro": "desconto fora do limite", "limites": lim}
    if parcelas < 1 or parcelas > f.parcelas_max:
        return {"ok": False, "erro": "número de parcelas fora do limite", "limites": lim}

    hoje = date.today()
    venc = date.fromisoformat(primeiro_vencimento) if primeiro_vencimento else hoje + timedelta(days=3)
    if venc < hoje or venc > hoje + timedelta(days=PRIMEIRO_VENCIMENTO_MAX_DIAS):
        return {"ok": False, "erro": "primeiro vencimento fora do prazo", "limites": lim}

    total = round(divida.valor_atualizado * (1 - desconto), 2)
    if parcelas == 1:
        entrada, valor_parcela = total, total
    else:
        entrada = round(total * ENTRADA_MINIMA_PCT, 2)
        valor_parcela = round((total - entrada) / (parcelas - 1), 2) if parcelas > 1 else total
        if valor_parcela < PARCELA_MINIMA:
            return {"ok": False, "erro": "parcela abaixo do mínimo", "limites": lim}

    return {
        "ok": True,
        "contrato": divida.contrato,
        "valor_atualizado": divida.valor_atualizado,
        "desconto_percentual": desconto_percentual,
        "valor_acordo": total,
        "entrada": entrada,
        "parcelas": parcelas,
        "valor_parcela": valor_parcela,
        "primeiro_vencimento": venc.isoformat(),
    }
