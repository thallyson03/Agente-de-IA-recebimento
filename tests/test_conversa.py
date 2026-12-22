import asyncio
import os

os.environ.setdefault("DATABASE_URL", "sqlite:///./teste.db")

from app import db  # noqa: E402
from app.agente import conversa  # noqa: E402
from app.agente.prompt_v2 import montar_prompt_v2  # noqa: E402
from app.diretrizes.consulta import semear_se_vazio  # noqa: E402


def test_sem_diagnostico_bloqueia_proposta():
    erro = conversa.guardar_simulacao({"identidade_confirmada": True})
    assert erro and "registrar_diagnostico" in erro["erro"]


def test_sem_identidade_bloqueia():
    assert conversa.guardar_simulacao({"diagnostico": {"preferencia": "a_vista"}})["ok"] is False


def test_diagnostico_sem_orcamento_ainda_bloqueia():
    est = {"identidade_confirmada": True, "diagnostico": {"preferencia": "parcelado", "motivo_atraso": "vendas"}}
    assert "orçamento" in conversa.guardar_simulacao(est)["erro"]


def test_libera_com_valor_mensal_a_vista_ou_pedido_direto():
    for d in ({"preferencia": "parcelado", "valor_mensal_possivel": 300},
              {"preferencia": "a_vista"},
              {"preferencia": "nao_informou", "cliente_pediu_proposta_direto": True}):
        assert conversa.guardar_simulacao({"identidade_confirmada": True, "diagnostico": d}) is None


def test_limpeza_de_texto_robotico():
    t = ("Quantas parcelas você gostaria? (máximo de 12)(aguardando sua resposta)…\n"
         "- Desconto de 10 %\n**Total**: R$ 100")
    limpo = conversa.limpar(t)
    assert "máximo" not in limpo and "aguardando" not in limpo
    assert "- " not in limpo and "**" not in limpo and "10%" in limpo


def test_reescrita_quando_ha_termos_internos():
    async def reescrever(instrucao):
        assert "simulador" in instrucao
        return "Essa condição cabe no seu orçamento. Quer seguir com ela?"

    r = asyncio.run(conversa.revisar_resposta("Está dentro dos limites do simulador. Aceita?", reescrever))
    assert "simulador" not in r and "orçamento" in r


def test_mantem_original_se_reescrita_piorar():
    async def reescrever(_):
        return "segundo o simulador e a política e o sistema"
    r = asyncio.run(conversa.revisar_resposta("Dentro do limite. Aceita?", reescrever))
    assert r == "Dentro do limite. Aceita?"


def test_prompt_inclui_contexto():
    db.criar_tabelas()
    semear_se_vazio()
    p = montar_prompt_v2("Ana", "Feirão de Renegociação", "Intenção de regularizar", None, True)
    assert "Feirão de Renegociação" in p and "Cliente: Ana" in p and "ainda NÃO feito" in p
    assert "{" not in p.split("# Exemplos")[0]


def test_texto_proposta_sem_ambiguidade():
    p = {"valor_acordo": 5693.78, "entrada": 569.38, "parcelas": 6, "valor_parcela": 1024.88,
         "primeiro_vencimento": "2026-12-25"}
    assert conversa.texto_proposta(p) == ("entrada de R$ 569,38 até 25/12 + 5 parcelas mensais de "
                                          "R$ 1.024,88, total de R$ 5.693,78")
    p.update(parcelas=1, valor_acordo=5124.40)
    assert conversa.texto_proposta(p) == "pagamento único de R$ 5.124,40 até 25/12"
