"""API do agente de cobrança.

Endpoints:
  POST /kommo/mensagem  -> webhook da conta: "Mensagem recebida"
  POST /kommo/etapa     -> webhook: "Lead adicionado" / "Mudança de etapa"
  POST /kommo/agente    -> URL configurada no bloco "Agente IA" do Salesbot
  POST /disparo         -> inicia conversa com um lead (mensagem ou template)
  GET  /saude
"""
import hmac
import logging

from contextlib import asynccontextmanager

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request

from app import db, orquestrador
from app.diretrizes.consulta import garantir_codigos_ausentes, semear_se_vazio
from app.config import lista, settings
from app.kommo.auth import token_valido
from app.kommo.webhooks import ler_etapas, ler_mensagem

logging.basicConfig(level=logging.INFO)
log = logging.getLogger("api")

ETAPAS_IA = {int(x) for x in lista(settings.etapas_ia)}



@asynccontextmanager
async def ciclo_de_vida(_app: FastAPI):
    db.criar_tabelas()
    semear_se_vazio()
    garantir_codigos_ausentes()
    yield


app = FastAPI(title="Agente de cobrança", lifespan=ciclo_de_vida)


async def _corpo(request: Request) -> dict:
    """Lê form-urlencoded (webhooks) ou JSON (widget_request da documentação Kommo)."""
    tipo = (request.headers.get("content-type") or "").split(";")[0].strip().lower()
    if tipo == "application/json":
        bruto = await request.json()
        return _achatar(bruto if isinstance(bruto, dict) else {})
    form = await request.form()
    dados = {k: str(v) for k, v in form.items()}
    log.debug("webhook %s: %s", request.url.path, dados)
    return dados


def _achatar(dados: dict, prefixo: str = "") -> dict:
    """{'data': {'lead_id': 1}} -> {'data[lead_id]': '1'}; mantém chaves já planas."""
    saida: dict[str, str] = {}
    for chave, valor in dados.items():
        caminho = f"{prefixo}[{chave}]" if prefixo else str(chave)
        if isinstance(valor, dict):
            saida.update(_achatar(valor, caminho if prefixo else chave))
        elif valor is None:
            continue
        else:
            saida[caminho] = str(valor)
    return saida


@app.post("/kommo/mensagem")
async def webhook_mensagem(request: Request):
    m = ler_mensagem(await _corpo(request))
    if m:
        orquestrador.receber_mensagem(m)
    return {"ok": True}


@app.post("/kommo/etapa")
async def webhook_etapa(request: Request):
    for ev in ler_etapas(await _corpo(request)):
        orquestrador.atualizar_etapa(ev, ETAPAS_IA)
    return {"ok": True}


@app.post("/kommo/agente")
async def widget_request(request: Request, tarefas: BackgroundTasks):
    dados = await _corpo(request)
    if not token_valido(dados.get("token", "")):
        raise HTTPException(401, "token inválido")
    lead_bruto = dados.get("data[lead_id]") or dados.get("lead_id", "")
    try:
        lead_id = int(lead_bruto)
    except ValueError:
        raise HTTPException(400, "lead_id ausente")
    return_url = dados.get("return_url", "")
    if not return_url:
        raise HTTPException(400, "return_url ausente")
    mensagem = dados.get("data[mensagem]") or dados.get("data[message]") or ""
    tarefas.add_task(orquestrador.atender, lead_id, mensagem, return_url)
    return {"ok": True}


def _bearer_ok(authorization: str) -> bool:
    prefixo = "Bearer "
    if not authorization.startswith(prefixo):
        return False
    return hmac.compare_digest(authorization[len(prefixo):], settings.disparo_token)


@app.post("/disparo")
async def disparo(request: Request):
    """Escolhe um lead e dispara o Salesbot: mensagem livre ou template, conforme a janela."""
    if not settings.disparo_token:
        raise HTTPException(503, "disparo desabilitado")
    if not _bearer_ok(request.headers.get("authorization", "")):
        raise HTTPException(401, "token inválido")
    try:
        corpo = await request.json()
        lead_id = int(corpo["lead_id"])
    except Exception:
        raise HTTPException(400, "lead_id ausente")
    try:
        return await orquestrador.iniciar_contato(lead_id)
    except orquestrador.DisparoRecusado as e:
        raise HTTPException(e.status, e.motivo)


@app.get("/saude")
def saude():
    return {"ok": True}
