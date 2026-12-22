import asyncio

from app.config import settings
from app.funil import maquina, sinais
from app.funil.regras import EstadoFunil

INTENCAO, IDENT, CONTRATO, ACORDADA, VENC = 1, 2, 3, 4, 50


def _configurar(monkeypatch):
    monkeypatch.setattr(settings, "pipeline_id", 99)
    monkeypatch.setattr(settings, "etapa_intencao_regularizar", INTENCAO)
    monkeypatch.setattr(settings, "etapa_identificacao_interesse", IDENT)
    monkeypatch.setattr(settings, "etapa_em_contrato", CONTRATO)
    monkeypatch.setattr(settings, "etapa_negociacao_acordada", ACORDADA)


def test_so_identidade_nao_move(monkeypatch):
    _configurar(monkeypatch)
    e = EstadoFunil(identidade_confirmada=True)
    assert maquina.decidir(e, INTENCAO).movido is False


def test_so_interesse_sem_identidade_nao_move(monkeypatch):
    _configurar(monkeypatch)
    e = EstadoFunil(interesse_confirmado=True)
    assert maquina.decidir(e, INTENCAO).movido is False


def test_identidade_mais_interesse_move_para_identificacao(monkeypatch):
    _configurar(monkeypatch)
    e = EstadoFunil(identidade_confirmada=True, interesse_confirmado=True)
    r = maquina.decidir(e, INTENCAO)
    assert r.movido and r.destino == "identificacao_interesse"


def test_ordem_dos_eventos_nao_importa(monkeypatch):
    _configurar(monkeypatch)
    e = EstadoFunil()
    maquina.aplicar_sinal(e, "interesse", "quero negociar")
    assert maquina.decidir(e, INTENCAO).movido is False
    maquina.aplicar_ferramenta(e, "verificar_identidade", {"ok": True})
    assert maquina.decidir(e, INTENCAO).destino == "identificacao_interesse"


def test_acordo_vai_para_em_contrato_mesmo_pulando_coluna(monkeypatch):
    _configurar(monkeypatch)
    e = EstadoFunil(identidade_confirmada=True, interesse_confirmado=True, acordo_aceito=True)
    assert maquina.decidir(e, INTENCAO).destino == "em_contrato"


def test_contrato_assinado_vai_para_negociacao_acordada(monkeypatch):
    _configurar(monkeypatch)
    e = EstadoFunil(identidade_confirmada=True, interesse_confirmado=True, acordo_aceito=True)
    assert maquina.decidir(e, CONTRATO).movido is False
    maquina.aplicar_contrato_assinado(e)
    assert maquina.decidir(e, CONTRATO).destino == "negociacao_acordada"


def test_nao_move_para_tras_nem_fora_das_colunas_do_agente(monkeypatch):
    _configurar(monkeypatch)
    e = EstadoFunil(identidade_confirmada=True, interesse_confirmado=True)
    assert maquina.decidir(e, CONTRATO).movido is False
    assert maquina.decidir(e, VENC).movido is False


def test_recusa_vai_para_perdido_mas_nao_depois_do_acordo(monkeypatch):
    _configurar(monkeypatch)
    e = EstadoFunil(recusa_explicita=True)
    assert maquina.decidir(e, IDENT).destino == "perdido"
    e.acordo_aceito = True
    assert maquina.decidir(e, CONTRATO).destino != "perdido"


def test_evidencia_precisa_existir_na_mensagem_do_cliente():
    msgs = ["Oi, tudo bem?", "Quero negociar sim, quanto fica?"]
    assert sinais.evidencia_valida("quero negociar", msgs)
    assert sinais.evidencia_valida("Quanto fica", msgs)
    assert not sinais.evidencia_valida("aceito a proposta", msgs)


def test_sinal_direto_de_botao():
    assert sinais.sinal_direto("Quero negociar") == "interesse"
    assert sinais.sinal_direto("Não tenho interesse, obrigado") == "recusa"
    assert sinais.sinal_direto("oi") is None


def test_avaliar_e_mover_chama_kommo_e_registra_nota(monkeypatch):
    _configurar(monkeypatch)
    chamadas = []

    class FakeKommo:
        async def mover_etapa(self, lead, status, pipeline):
            chamadas.append(("mover", lead, status, pipeline))

        async def nota(self, lead, texto):
            chamadas.append(("nota", lead, texto))

    e = EstadoFunil()
    maquina.aplicar_ferramenta(e, "verificar_identidade", {"ok": True})
    maquina.aplicar_sinal(e, "interesse", "quero negociar")
    r = asyncio.run(maquina.avaliar_e_mover(10, e, INTENCAO, FakeKommo()))
    assert r.movido
    assert chamadas[0] == ("mover", 10, IDENT, 99)
    assert "Identificação de interesse" in chamadas[1][2] and "quero negociar" in chamadas[1][2]


def test_registrar_sinal_exige_trecho_do_cliente():
    from app import db
    from app.agente import ferramentas

    with db.Sessao() as s:
        conv = db.Conversa(lead_id=77, historico=[], estado_funil={})
        s.add(conv)
        ctx = ferramentas.Contexto(77, conv, ["Quero negociar sim"])
        ok = asyncio.run(ferramentas.executar(
            "registrar_sinal", {"sinal": "interesse", "evidencia": "quero negociar"}, ctx))
        ruim = asyncio.run(ferramentas.executar(
            "registrar_sinal", {"sinal": "interesse", "evidencia": "aceito a proposta"}, ctx))
    assert '"ok": true' in ok
    assert ctx.estado.interesse_confirmado is True
    assert '"ok": false' in ruim


def test_assinatura_confirmada_move_para_negociacao_acordada(monkeypatch):
    from app import db, orquestrador
    from app.funil import estado as estado_funil

    _configurar(monkeypatch)
    estado = EstadoFunil(identidade_confirmada=True, interesse_confirmado=True, acordo_aceito=True)
    estado_funil.salvar(88, estado)
    with db.Sessao() as s:
        s.merge(db.LeadAtendido(lead_id=88, status_id=CONTRATO, pipeline_id=99, ativo=True))
        s.commit()

    chamadas = []

    async def mover(lead, status, pipeline):
        chamadas.append(("mover", lead, status, pipeline))

    async def nota(lead, texto):
        chamadas.append(("nota", lead, texto))

    monkeypatch.setattr(orquestrador.kommo, "mover_etapa", mover)
    monkeypatch.setattr(orquestrador.kommo, "nota", nota)
    resultado = asyncio.run(orquestrador.confirmar_assinatura(88))
    assert resultado["ok"] is True
    assert chamadas[0] == ("mover", 88, ACORDADA, 99)
    with db.Sessao() as s:
        assert s.get(db.LeadAtendido, 88).status_id == ACORDADA
        assert s.get(db.Conversa, 88).estado_funil["contrato_assinado"] is True
