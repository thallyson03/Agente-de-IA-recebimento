"""Testes sem rede: regras, ferramentas, leitura de webhooks e o fluxo do endpoint do widget."""
import asyncio
import json
import os

os.environ["DATABASE_URL"] = "sqlite:///./teste.db"
if os.path.exists("teste.db"):
    os.remove("teste.db")

from fastapi.testclient import TestClient  # noqa: E402

from app import db, orquestrador  # noqa: E402
from app.agente import ferramentas  # noqa: E402
from app.dividas.repositorio import Divida  # noqa: E402
from app.kommo.webhooks import ler_etapas, ler_mensagem  # noqa: E402
from app.negociacao import regras  # noqa: E402

db.criar_tabelas()
DIV = Divida("CT-1", "teste", 1000, 1500, 95, "2026-09-01")


def _semear_carteira_teste():
    from app.dividas.carteira import importar_registros

    importar_registros([
        {
            "cpf": "12345678909", "nome": "Cliente Teste", "telefone": "11999999999",
            "contrato": "CT-0001", "descricao": "Empréstimo pessoal",
            "valor_original": 1200.00, "valor_atualizado": 1530.40,
            "dias_atraso": 95, "vencimento_original": "2026-09-12",
        },
        {
            "cpf": "98765432100", "nome": "Cliente Dois", "telefone": "11988888888",
            "contrato": "CT-0001", "descricao": "Empréstimo pessoal",
            "valor_original": 1200.00, "valor_atualizado": 1530.40,
            "dias_atraso": 95, "vencimento_original": "2026-09-12",
        },
    ])
    with db.Sessao() as s:
        s.get(db.ClienteCarteira, "12345678909").lead_id = 1
        s.get(db.ClienteCarteira, "98765432100").lead_id = 7
        s.commit()


_semear_carteira_teste()


def test_regras_limites():
    assert regras.simular(DIV, 30, 1)["ok"] is False          # faixa 91-180 permite até 25%
    r = regras.simular(DIV, 25, 10)
    assert r["ok"] and r["valor_acordo"] == 1125.0
    assert round(r["entrada"] + r["valor_parcela"] * 9, 1) == 1125.0
    assert regras.simular(DIV, 0, 11)["ok"] is False
    assert regras.simular(Divida("x", "", 100, 100, 95, ""), 0, 10)["erro"] == "parcela abaixo do mínimo"


def _rodar(nome, entrada, ctx):
    return json.loads(asyncio.run(ferramentas.executar(nome, entrada, ctx)))


def test_ferramentas_exigem_identidade_e_proposta_valida():
    with db.Sessao() as s:
        conv = db.Conversa(lead_id=1, historico=[])
        s.add(conv)
        ctx = ferramentas.Contexto(1, conv)
        assert _rodar("consultar_dividas", {}, ctx)["ok"] is False
        assert _rodar("verificar_identidade", {"cpf": "000"}, ctx)["ok"] is False
        assert _rodar("verificar_identidade", {"cpf": "123.456.789-09"}, ctx)["ok"] is True
        assert _rodar("consultar_dividas", {}, ctx)["ok"] is True
        assert _rodar("simular_acordo", {"contrato": "CT-0001", "desconto_percentual": 10, "parcelas": 1}, ctx)["ok"] is False
        assert _rodar("registrar_diagnostico", {"preferencia": "a_vista"}, ctx)["ok"] is True
        sim = _rodar("simular_acordo", {"contrato": "CT-0001", "desconto_percentual": 10, "parcelas": 1}, ctx)
        assert sim["ok"] and sim["valor_acordo"] == 1377.36
        assert sim["texto_proposta"].startswith("pagamento único")
        assert _rodar("fechar_acordo", {"proposta_id": "inventada"}, ctx)["ok"] is False
        ac = _rodar("fechar_acordo", {"proposta_id": sim["proposta_id"]}, ctx)
        assert ac["ok"] and ac["acordo_id"].startswith("AC-")
        assert _rodar("fechar_acordo", {"proposta_id": sim["proposta_id"]}, ctx)["ok"] is False  # não reutiliza


def test_api_de_simulacao_nao_inventa_valor(monkeypatch):
    from app.config import settings

    monkeypatch.setattr(settings, "simulacao_provedor", "api")
    monkeypatch.setattr(settings, "simulacao_api_url", "https://sistema.exemplo/simulacao")
    with db.Sessao() as s:
        conv = db.Conversa(lead_id=7, historico=[], identidade_verificada=True)
        s.add(conv)
        ctx = ferramentas.Contexto(7, conv)
        consulta = _rodar("consultar_dividas", {}, ctx)
        assert _rodar("registrar_diagnostico", {"preferencia": "a_vista"}, ctx)["ok"] is True
        sim = _rodar("simular_acordo", {
            "contrato": "CT-0001", "desconto_percentual": 25, "parcelas": 1,
        }, ctx)
    assert consulta["ok"] is False and "valor" not in consulta["erro"]
    assert sim["ok"] is False and "proposta_id" not in sim and "valor_acordo" not in sim
    assert "indisponível" in sim["erro"]


def test_diretrizes_sao_chunks_do_banco():
    from app.agente.prompt_v3 import montar_prompt_v3
    from app.diretrizes.consulta import consultar, fatiar, semear_se_vazio

    semear_se_vazio()
    assert semear_se_vazio() == 0  # não regrava por cima do que já está no banco

    longo = ("Cobrança apenas em dia útil, com linguagem respeitosa. " * 30) + "\n\n" + (
        "É vedado constranger o devedor perante terceiros. " * 30)
    partes = fatiar(longo, tamanho=280, sobreposicao=40)
    assert len(partes) >= 2
    assert all(len(p) <= 280 for p in partes)

    protesto = consultar("vocês vão protestar meu nome?")
    texto = " ".join(c["texto"] for c in protesto["chunks"])
    assert protesto["aviso"] is None
    assert "protesto" in texto
    assert "Código de Defesa do Consumidor" in texto

    fora = consultar("qual a cor da lua em Marte")
    texto_fora = " ".join(c["texto"] for c in fora["chunks"])
    assert fora["aviso"]
    assert "Marte" not in texto_fora

    prompt = montar_prompt_v3(consulta="meu advogado vai entrar em contato")
    assert "[transbordo parte 1]" in prompt
    assert "advogado" in prompt
    assert "conhecimento próprio" in prompt


def _silenciar_kommo(monkeypatch, janela=False):
    chamadas = []

    async def bot(lead_id, bot_id=None):
        chamadas.append((lead_id, bot_id))

    async def tags(lead_id):
        return []

    async def nota(lead_id, texto):
        return None

    async def consulta_janela(lead_id, desde):
        return janela

    async def na_carteira(lead_id):
        return True

    monkeypatch.setattr(orquestrador.kommo, "iniciar_salesbot", bot)
    monkeypatch.setattr(orquestrador.kommo, "tags_do_lead", tags)
    monkeypatch.setattr(orquestrador.kommo, "nota", nota)
    monkeypatch.setattr(orquestrador.kommo, "cliente_escreveu_na_janela", consulta_janela)
    monkeypatch.setattr(orquestrador.repositorio, "vincular_lead", na_carteira)
    return chamadas


def _lead(lead_id, ativo=True, entrada=False):
    with db.Sessao() as s:
        s.merge(db.LeadAtendido(
            lead_id=lead_id, status_id=1, ativo=ativo,
            ultima_entrada_em=db.agora() if entrada else None,
        ))
        s.commit()


def test_disparo_janela_aberta_manda_primeira_mensagem(monkeypatch):
    from app.diretrizes.consulta import garantir_codigos_ausentes, semear_se_vazio

    from app.config import settings

    semear_se_vazio()
    garantir_codigos_ausentes()
    chamadas = _silenciar_kommo(monkeypatch, janela=False)
    enviados = []

    async def chat(url, texto, acao="responder"):
        enviados.append((url, texto, acao))

    async def modelo(*_a, **_k):
        raise AssertionError("a primeira mensagem não vem do modelo")

    monkeypatch.setattr(orquestrador.kommo, "responder_no_chat", chat)
    monkeypatch.setattr(orquestrador.agente, "responder", modelo)
    _lead(80, entrada=True)
    orquestrador._em_execucao.pop(80, None)

    r = asyncio.run(orquestrador.iniciar_contato(80))
    assert r["modo"] == "mensagem"
    assert chamadas == [(80, settings.kommo_bot_id)]
    asyncio.run(orquestrador.atender(80, "", "https://k/abertura"))
    assert enviados == [("https://k/abertura", enviados[0][1], "responder")]
    assert "CPF" in enviados[0][1]
    with db.Sessao() as s:
        conv = s.get(db.Conversa, 80)
        assert "CPF" in conv.historico[-1]["content"][0]["text"]


def test_disparo_janela_fechada_aciona_template(monkeypatch):
    from app.config import settings

    chamadas = _silenciar_kommo(monkeypatch, janela=False)
    monkeypatch.setattr(settings, "kommo_bot_template_id", 777)
    _lead(82)
    orquestrador._em_execucao.pop(82, None)
    r = asyncio.run(orquestrador.iniciar_contato(82))
    assert r["modo"] == "template"
    assert chamadas == [(82, 777)]
    with db.Sessao() as s:
        assert s.get(db.Abertura, 82) is None


def test_disparo_sem_template_recusa_janela_fechada(monkeypatch):
    from app.config import settings

    chamadas = _silenciar_kommo(monkeypatch, janela=False)
    monkeypatch.setattr(settings, "kommo_bot_template_id", 0)
    _lead(83)
    orquestrador._em_execucao.pop(83, None)
    try:
        asyncio.run(orquestrador.iniciar_contato(83))
        raise AssertionError("deveria recusar")
    except orquestrador.DisparoRecusado as e:
        assert e.status == 422
    assert chamadas == []


def test_mensagem_do_cliente_tem_prioridade_sobre_a_abertura(monkeypatch):
    vistos = []
    enviados = []

    async def chat(url, texto, acao="responder"):
        enviados.append(texto)

    async def responder(lead_id, msgs):
        vistos.append(msgs)
        return orquestrador.agente.Resposta(texto="eco do cliente")

    monkeypatch.setattr(orquestrador.kommo, "responder_no_chat", chat)
    monkeypatch.setattr(orquestrador.agente, "responder", responder)
    with db.Sessao() as s:
        s.merge(db.Abertura(lead_id=81, texto="ABERTURA", criada_em=db.agora()))
        s.add(db.MensagemPendente(msg_id="m81", lead_id=81, texto="quero negociar"))
        s.commit()
    asyncio.run(orquestrador.atender(81, "", "https://k/cliente"))
    assert vistos == [["quero negociar"]]
    assert enviados == ["eco do cliente"]


def test_webhook_grava_horario_da_mensagem_do_cliente(monkeypatch):
    monkeypatch.setattr(orquestrador, "_agendar", lambda lead_id: None)

    async def sync_ok(lead_id):
        return True

    monkeypatch.setattr(orquestrador, "sincronizar_lead_da_kommo", sync_ok)

    async def na_carteira(lead_id):
        return True

    monkeypatch.setattr(orquestrador.repositorio, "vincular_lead", na_carteira)
    _lead(90)
    from app.kommo.webhooks import MensagemRecebida
    asyncio.run(orquestrador.receber_mensagem(
        MensagemRecebida("id90", "oi", 90, "waba", True, "1700000000")))
    with db.Sessao() as s:
        reg = s.get(db.LeadAtendido, 90)
        momento = reg.ultima_entrada_em
        if momento.tzinfo is None:
            momento = momento.replace(tzinfo=orquestrador.timezone.utc)
        assert int(momento.timestamp()) == 1700000000


def test_audio_vira_mensagem_pendente(monkeypatch):
    agendados = []
    monkeypatch.setattr(orquestrador, "_agendar", agendados.append)

    async def pode(m):
        return True

    async def para_texto(lead_id, tipo, anexo_tipo, link, nome):
        return "[Áudio do cliente, transcrito] quero negociar"

    monkeypatch.setattr(orquestrador, "_pode_atender", pode)
    monkeypatch.setattr(orquestrador.midia, "para_texto", para_texto)
    _lead(91)
    from app.kommo.webhooks import MensagemRecebida
    m = MensagemRecebida("id91", "", 91, "waba", True, "1700000000", tipo="voice", anexo_tipo="voice",
                         anexo_link="https://amojo.kommo.com/attachments/a/b/file.ogg", anexo_nome="file.ogg")

    async def cenario():
        await orquestrador.receber_mensagem(m)
        await asyncio.gather(*orquestrador._tarefas_midia)
        await orquestrador.receber_mensagem(m)
        await asyncio.gather(*orquestrador._tarefas_midia)

    asyncio.run(cenario())
    assert agendados == [91]
    with db.Sessao() as s:
        textos = s.scalars(orquestrador.select(db.MensagemPendente.texto)
                           .where(db.MensagemPendente.lead_id == 91)).all()
    assert textos == ["[Áudio do cliente, transcrito] quero negociar"]


def test_responder_no_chat_envia_json_do_widget(monkeypatch):
    from app.kommo.cliente import Kommo

    enviados = []

    async def fake_req(self, metodo, url, **kw):
        enviados.append((metodo, url, kw.get("json")))

    monkeypatch.setattr(Kommo, "_req", fake_req)
    texto = "Olá! Pode me informar o seu CPF para eu confirmar a identidade e seguir com o atendimento?"
    asyncio.run(Kommo().responder_no_chat("https://k/continue/1", texto))
    asyncio.run(Kommo().responder_no_chat("https://k/continue/2", None, acao="nada"))
    assert enviados == [
        ("POST", "https://k/continue/1", {
            "data": {"acao": "responder", "resposta": texto, "tem_resposta": "1"},
        }),
        ("POST", "https://k/continue/2", {
            "data": {"acao": "nada", "resposta": "", "tem_resposta": "0"},
        }),
    ]


def test_tela_de_importacao():
    from app import main

    with TestClient(main.app) as c:
        raiz = c.get("/", follow_redirects=False)
        assert raiz.status_code in (302, 307)
        assert raiz.headers["location"] == "/importar"
        pagina = c.get("/importar")
        assert pagina.status_code == 200
        assert "Importar base de clientes" in pagina.text
        assert 'id="arquivo"' in pagina.text


def test_disparo_exige_token(monkeypatch):
    from app import main
    from app.config import settings

    monkeypatch.setattr(settings, "disparo_token", "segredo")
    with TestClient(main.app) as c:
        assert c.post("/disparo", json={"lead_id": 1}).status_code == 401
        r = c.post("/disparo", json={"lead_id": 99999}, headers={"Authorization": "Bearer segredo"})
        assert r.status_code == 409
        monkeypatch.setattr(settings, "disparo_token", "")
        assert c.post("/disparo", json={"lead_id": 1}, headers={"Authorization": "Bearer segredo"}).status_code == 503


def test_leitura_webhooks():
    m = ler_mensagem({"message[add][0][id]": "abc", "message[add][0][text]": " Oi ",
                      "message[add][0][entity_id]": "71226401", "message[add][0][entity_type]": "lead",
                      "message[add][0][type]": "incoming", "message[add][0][origin]": "waba"})
    assert m.lead_id == 71226401 and m.texto == "Oi" and m.entrada
    ev = ler_etapas({"leads[status][0][id]": "5", "leads[status][0][status_id]": "77",
                     "leads[status][0][pipeline_id]": "9"})
    assert ev[0].lead_id == 5 and ev[0].status_id == 77


def test_leitura_mensagem_com_anexo():
    m = ler_mensagem({"message[add][0][id]": "v1", "message[add][0][text]": "",
                      "message[add][0][entity_id]": "10", "message[add][0][entity_type]": "lead",
                      "message[add][0][type]": "incoming", "message[add][0][message_type]": "voice",
                      "message[add][0][attachment][type]": "voice",
                      "message[add][0][attachment][link]": "https://amojo.kommo.com/attachments/a/b/audio.ogg",
                      "message[add][0][attachment][file_name]": "audio.ogg"})
    assert m.texto == "" and m.tipo == "voice" and m.anexo_tipo == "voice"
    assert m.anexo_link.endswith("audio.ogg") and m.anexo_nome == "audio.ogg"


def test_midia_classifica_e_converte(monkeypatch):
    from app.agente import midia

    assert midia.classificar("voice", "voice", "file.ogg") == "audio"
    assert midia.classificar("picture", "picture", "file.jpeg") == "imagem"
    assert midia.classificar("file", "file", "foto.PNG") == "imagem"
    assert midia.classificar("sticker", "sticker", "a.webp") == "ignorar"
    assert midia.classificar("file", "file", "contrato.pdf") == "outro"

    async def fake_baixar(link, limite):
        return b"x" * 10, "image/jpeg", "file.m4a"

    async def fake_transcrever(conteudo, nome):
        return "consigo pagar 300 no dia 10"

    async def fake_descrever(conteudo, tipo):
        return "Comprovante de Pix de R$ 300,00."

    monkeypatch.setattr(midia, "baixar", fake_baixar)
    monkeypatch.setattr(midia, "transcrever", fake_transcrever)
    monkeypatch.setattr(midia, "descrever_imagem", fake_descrever)
    link = "https://amojo.kommo.com/attachments/a/b/file"
    audio = asyncio.run(midia.para_texto(1, "voice", "voice", link + ".ogg", "file.ogg"))
    assert audio == "[Áudio do cliente, transcrito] consigo pagar 300 no dia 10"
    imagem = asyncio.run(midia.para_texto(1, "picture", "picture", link + ".jpeg", "file.jpeg"))
    assert imagem.startswith("[Imagem enviada pelo cliente] Comprovante")
    assert asyncio.run(midia.para_texto(1, "sticker", "sticker", link, "a.webp")) is None
    assert "PDF" in asyncio.run(midia.para_texto(1, "file", "file", link + ".pdf", "contrato.pdf"))

    async def falha(conteudo, nome):
        raise RuntimeError("groq fora")

    monkeypatch.setattr(midia, "transcrever", falha)
    assert asyncio.run(midia.para_texto(1, "voice", "voice", link + ".ogg", "file.ogg")) == midia.AUDIO_FALHOU


def test_filtro_esconde_links_de_midia():
    import logging
    from app.agente.midia import SemLinksDeMidia

    def registro(msg):
        return logging.LogRecord("httpx", logging.INFO, "", 0, msg, None, None)

    filtro = SemLinksDeMidia()
    assert not filtro.filter(registro("GET https://amojo.kommo.com/v2/x/attachments/y/file.ogg"))
    assert not filtro.filter(registro("GET https://drive-c.kommo.com/download/a/b/file.m4a"))
    assert filtro.filter(registro("GET https://gtcrm.kommo.com/api/v4/leads/1"))


def test_endpoint_widget_responde_no_chat(monkeypatch):
    from app import main
    from app.agente import agente

    enviados = []

    async def fake_responder(lead_id, msgs):
        return agente.Resposta(texto=f"eco: {msgs[0]}")

    async def fake_chat(url, texto, acao="responder"):
        enviados.append((url, texto, acao))

    monkeypatch.setattr(agente, "responder", fake_responder)
    monkeypatch.setattr(orquestrador.kommo, "responder_no_chat", fake_chat)

    with TestClient(main.app) as c:
        r = c.post("/kommo/agente", data={"token": "x", "data[lead_id]": "42",
                                          "data[mensagem]": "Oie teste", "return_url": "https://k/continue/1"})
        assert r.status_code == 200
        r2 = c.post("/kommo/agente", json={
            "token": "x",
            "data": {"lead_id": 42, "message": "json kommo"},
            "return_url": "https://k/continue/2",
        })
        assert r2.status_code == 200
    assert enviados == [
        ("https://k/continue/1", "eco: Oie teste", "responder"),
        ("https://k/continue/2", "eco: json kommo", "responder"),
    ]


def test_achatar_json_do_widget():
    from app.main import _achatar

    plano = _achatar({"token": "abc", "data": {"lead_id": 7, "mensagem": "oi"}, "return_url": "u"})
    assert plano["token"] == "abc"
    assert plano["data[lead_id]"] == "7"
    assert plano["data[mensagem]"] == "oi"
    assert plano["return_url"] == "u"


def test_ferramentas_openai_e_historico_misto():
    from app.agente import agente

    tools = agente._ferramentas_openai()
    assert tools[0]["type"] == "function"
    assert tools[0]["function"]["name"] == "verificar_identidade"
    assert "properties" in tools[0]["function"]["parameters"]

    antigo = [
        {"role": "user", "content": "oi"},
        {"role": "assistant", "content": [
            {"type": "text", "text": "cpf?"},
            {"type": "tool_use", "id": "t1", "name": "verificar_identidade", "input": {"cpf": "1"}},
        ]},
        {"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "t1", "content": "{\"ok\": false}"},
        ]},
    ]
    n = agente._normalizar_historico(antigo)
    assert n[0] == {"role": "user", "content": "oi"}
    assert n[1]["role"] == "assistant" and n[1]["tool_calls"][0]["id"] == "t1"
    assert n[2]["role"] == "tool" and n[2]["tool_call_id"] == "t1"
    assert n[2]["name"] == "verificar_identidade"  # Groq gpt-oss exige name no role=tool


def test_importa_carteira_e_confere_cpf_do_lead():
    from app.dividas.carteira import linhas_para_registros, normalizar_telefone
    from app.dividas import repositorio

    linhas = [
        ["Cpf", "NomeCliente", "ContatoCliente", "Credito", "NomeProduto",
         "ValorAutorizado", "SaldoGeral", "Atraso", "VenctoMaisAtrasado"],
        ["11122233344", "Cliente Planilha", "(91) 9 9999-0000", "CT-99", "GIRO GRUPO",
         "4414.26", "5693.78", "354", "46003"],
    ]
    regs = linhas_para_registros(linhas)
    assert regs[0]["cpf"] == "11122233344"
    assert regs[0]["telefone"] == normalizar_telefone("91999990000")
    assert regs[0]["contrato"] == "CT-99"
    assert regs[0]["valor_atualizado"] == 5693.78
    assert regs[0]["dias_atraso"] == 354
    assert regs[0]["vencimento_original"] == "2025-12-12"

    from app.dividas.carteira import importar_registros, vincular_por_telefones
    importar_registros(regs)
    assert vincular_por_telefones(55, ["5591999990000"]).cpf == "11122233344"
    assert asyncio.run(repositorio.verificar_identidade(55, "111.222.333-44")) is True
    assert asyncio.run(repositorio.verificar_identidade(55, "12345678909")) is False
    dividas = asyncio.run(repositorio.buscar_dividas(55))
    assert len(dividas) == 1 and dividas[0].contrato == "CT-99"


def test_vincula_telefone_sem_nono_digito_e_mascara_log():
    from app.dividas.carteira import (
        chave_telefone,
        importar_registros,
        mascarar_telefone,
        vincular_por_telefones,
    )

    assert chave_telefone("+55 91 99999-0000") == chave_telefone("9199990000")
    assert mascarar_telefone("(91) 9 9999-0000") == "91*****0000"
    importar_registros([{
        "cpf": "11122233344", "nome": "Cliente Planilha", "telefone": "(91) 9 9999-0000",
        "contrato": "CT-99", "descricao": "GIRO GRUPO",
        "valor_original": 100, "valor_atualizado": 100,
        "dias_atraso": 10, "vencimento_original": "2026-01-01",
    }])
    assert vincular_por_telefones(90, ["81988887777"]) is None
    assert vincular_por_telefones(91, ["9199990000"]).cpf == "11122233344"


def test_token_jwt_hs256(monkeypatch):
    import jwt as pyjwt
    from app.config import settings
    from app.kommo.auth import token_valido

    monkeypatch.setattr(settings, "kommo_secret", "segredo-de-teste-com-32-bytes!!")
    bom = pyjwt.encode({"account_id": 1}, settings.kommo_secret, algorithm="HS256")
    assert token_valido(bom) is True
    assert token_valido("Bearer " + bom) is True
    assert token_valido(pyjwt.encode({"a": 1}, "outra", algorithm="HS256")) is False
    assert token_valido("nao-e-jwt") is False
