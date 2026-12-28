"""API do agente de cobrança.

Endpoints:
  POST /kommo/mensagem  -> webhook da conta: "Mensagem recebida"
  POST /kommo/etapa     -> webhook: "Lead adicionado" / "Mudança de etapa"
  POST /kommo/agente    -> URL configurada no bloco "Agente IA" do Salesbot
  POST /disparo         -> inicia conversa com um lead (mensagem ou template)
  POST /carteira        -> importa a base de clientes a cobrar
  GET  /carteira        -> totais da base importada
  POST /contrato/assinado -> confirma assinatura e move o funil
  GET  /importar        -> tela para enviar a planilha
  GET  /saude
"""
import hmac
import logging
from pathlib import Path

from contextlib import asynccontextmanager

from fastapi import BackgroundTasks, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, RedirectResponse

from app import db, orquestrador
from app.agente.midia import SemLinksDeMidia
from app.diretrizes.consulta import atualizar_transbordo_se_original, garantir_codigos_ausentes, semear_se_vazio
from app.dividas import carteira
from app.config import settings
from app.kommo.auth import token_valido
from app.kommo.webhooks import ler_etapas, ler_mensagem

logging.basicConfig(level=logging.INFO)
logging.getLogger("httpx").addFilter(SemLinksDeMidia())
log = logging.getLogger("api")


@asynccontextmanager
async def ciclo_de_vida(_app: FastAPI):
    db.criar_tabelas()
    semear_se_vazio()
    garantir_codigos_ausentes()
    if atualizar_transbordo_se_original():
        log.info("diretriz de transbordo atualizada: doença segue no atendimento")
    log.info("disparo %s", "habilitado" if settings.disparo_token else "desabilitado: DISPARO_TOKEN vazio")
    yield


app = FastAPI(title="Agente de cobrança", lifespan=ciclo_de_vida)
PAGINA_IMPORTAR = Path(__file__).parent / "static" / "importar.html"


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
        await orquestrador.receber_mensagem(m)
    return {"ok": True}


@app.post("/kommo/etapa")
async def webhook_etapa(request: Request):
    for ev in ler_etapas(await _corpo(request)):
        orquestrador.atualizar_etapa(ev)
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


def _exigir_disparo(request: Request) -> None:
    if not settings.disparo_token:
        raise HTTPException(503, "disparo desabilitado")
    if not _bearer_ok(request.headers.get("authorization", "")):
        raise HTTPException(401, "token inválido")


@app.post("/contrato/assinado")
async def contrato_assinado(request: Request):
    """Confirmação da plataforma de assinatura. A palavra do cliente não move o lead."""
    _exigir_disparo(request)
    try:
        corpo = await request.json()
        lead_id = int(corpo["lead_id"])
    except Exception:
        raise HTTPException(400, "lead_id ausente")
    origem = str(corpo.get("origem") or "sistema de assinatura")
    return await orquestrador.confirmar_assinatura(lead_id, origem)


@app.post("/carteira")
async def importar_carteira(request: Request):
    """Importa a planilha (xlsx/csv) ou um JSON com a lista de clientes."""
    _exigir_disparo(request)
    try:
        tipo = (request.headers.get("content-type") or "").lower()
        if "multipart/form-data" in tipo:
            form = await request.form()
            arquivo = form.get("arquivo") or form.get("file")
            if arquivo is None or not getattr(arquivo, "filename", ""):
                raise ValueError("envie o arquivo no campo arquivo")
            registros = carteira.ler_arquivo(arquivo.filename, await arquivo.read())
        else:
            corpo = await request.json()
            if isinstance(corpo, dict) and "linhas" in corpo:
                registros = carteira.linhas_para_registros(corpo["linhas"])
            elif isinstance(corpo, list):
                registros = corpo
            else:
                raise ValueError("envie um arquivo ou a lista de clientes")
        return carteira.importar_registros(registros)
    except ValueError as e:
        raise HTTPException(400, str(e)) from e


@app.get("/carteira")
def ver_carteira(request: Request):
    _exigir_disparo(request)
    return carteira.resumo()


@app.get("/")
def raiz():
    return RedirectResponse("/importar")


@app.get("/importar")
def pagina_importar():
    return FileResponse(PAGINA_IMPORTAR)


@app.get("/saude")
def saude():
    return {"ok": True}
