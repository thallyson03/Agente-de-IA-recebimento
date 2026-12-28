"""Liga as peças: webhook de mensagem -> agrupamento -> Salesbot -> agente -> resposta no chat.

Estado de execução em memória: rode UM processo (uvicorn sem --workers) nesta versão.
Para escalar, mova `_agendados` e `_em_execucao` para o Redis.
"""
import asyncio
import logging
import time
from dataclasses import replace
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app import db
from app.agente import agente, midia
from app.config import lista, settings
from app.diretrizes.consulta import texto_vigente
from app.dividas import repositorio
from app.funil import config as funil_config
from app.funil import estado as estado_funil
from app.funil import maquina
from app.kommo.cliente import kommo
from app.kommo.webhooks import MensagemRecebida, MudancaEtapa

log = logging.getLogger("orquestrador")


class DisparoRecusado(Exception):
    def __init__(self, motivo: str, status: int = 409):
        super().__init__(motivo)
        self.motivo = motivo
        self.status = status

_agendados: dict[int, asyncio.Task] = {}
_em_execucao: dict[int, float] = {}   # lead_id -> momento em que o bot de conversa foi disparado
_template_em: dict[int, float] = {}   # não bloqueia a resposta se o cliente escrever
_tarefas_midia: set[asyncio.Task] = set()


# ---------- quem a IA atende ----------
def etapas_ia_atuais() -> set[int]:
    """Lê ETAPAS_IA a cada uso (não congela o valor da subida do processo)."""
    return {int(x) for x in lista(settings.etapas_ia)}


def atualizar_etapa(ev: MudancaEtapa, etapas_ia: set[int] | None = None) -> None:
    etapas = etapas_ia if etapas_ia is not None else etapas_ia_atuais()
    with db.Sessao() as s:
        reg = s.get(db.LeadAtendido, ev.lead_id) or db.LeadAtendido(lead_id=ev.lead_id)
        reg.pipeline_id, reg.status_id = ev.pipeline_id, ev.status_id
        # Sem ETAPAS_IA configurado, a IA atende qualquer coluna.
        reg.ativo = (ev.status_id in etapas) if etapas else True
        reg.atualizado_em = db.agora()
        s.add(reg)
        s.commit()
        log.info(
            "lead %s → status_id=%s ativo=%s (ETAPAS_IA=%s)",
            ev.lead_id, ev.status_id, reg.ativo, sorted(etapas) if etapas else "todas",
        )


def lead_atendido(lead_id: int) -> bool:
    with db.Sessao() as s:
        reg = s.get(db.LeadAtendido, lead_id)
        return bool(reg and reg.ativo)


async def sincronizar_lead_da_kommo(lead_id: int) -> bool:
    """Consulta o status atual na Kommo e atualiza leads_atendidos. Evita ativo=False obsoleto."""
    try:
        dados = await kommo.lead(lead_id)
    except Exception:
        log.exception("lead %s: falha ao sincronizar etapa na Kommo", lead_id)
        return lead_atendido(lead_id)
    status_id = dados.get("status_id")
    if status_id is None:
        return lead_atendido(lead_id)
    atualizar_etapa(MudancaEtapa(
        lead_id=lead_id,
        pipeline_id=int(dados.get("pipeline_id") or 0),
        status_id=int(status_id),
    ))
    return lead_atendido(lead_id)


# ---------- mensagem recebida ----------
async def receber_mensagem(m: MensagemRecebida) -> None:
    tem_midia = bool(m.anexo_link) or m.tipo != "text"
    if not m.entrada or not m.lead_id or not (m.texto or tem_midia):
        log.info("mensagem ignorada (entrada=%s lead=%s texto=%s)", m.entrada, m.lead_id, bool(m.texto))
        return
    if m.texto:
        if await _pode_atender(m):
            _enfileirar(m)
        return
    # Transcrever ou descrever leva alguns segundos; o webhook responde já.
    tarefa = asyncio.create_task(_receber_midia(m))
    _tarefas_midia.add(tarefa)
    tarefa.add_done_callback(_tarefas_midia.discard)


async def _receber_midia(m: MensagemRecebida) -> None:
    try:
        with db.Sessao() as s:
            if s.scalar(select(db.MensagemPendente.id).where(db.MensagemPendente.msg_id == m.msg_id)):
                log.info("lead %s: webhook de mensagem repetido (%s)", m.lead_id, m.msg_id)
                return
        if not await _pode_atender(m):
            return
        texto = await midia.para_texto(m.lead_id, m.tipo, m.anexo_tipo, m.anexo_link, m.anexo_nome)
        if texto is None:
            log.info("lead %s: mídia %s ignorada", m.lead_id, m.anexo_tipo or m.tipo)
            return
        _enfileirar(replace(m, texto=texto))
    except Exception:
        log.exception("lead %s: falha ao receber mídia", m.lead_id)


async def _pode_atender(m: MensagemRecebida) -> bool:
    origens = lista(settings.kommo_origens_permitidas)
    if origens and m.origem not in origens:
        log.info("lead %s: origem %r fora das permitidas", m.lead_id, m.origem)
        return False
    # Sempre sincroniza: o registro local pode estar desatualizado após mudar ETAPAS_IA.
    if not await sincronizar_lead_da_kommo(m.lead_id):
        log.warning(
            "lead %s: mensagem recebida mas lead fora das etapas da IA "
            "(confira ETAPAS_IA; inclua o status_id da coluna atual)",
            m.lead_id,
        )
        return False
    if not await repositorio.vincular_lead(m.lead_id):
        log.warning("lead %s: fora da carteira de cobrança (telefone não encontrado na base)", m.lead_id)
        return False
    return True


def _enfileirar(m: MensagemRecebida) -> None:
    _marcar_entrada(m)
    with db.Sessao() as s:
        try:
            s.add(db.MensagemPendente(msg_id=m.msg_id, lead_id=m.lead_id, texto=m.texto))
            s.commit()
        except IntegrityError:
            log.info("lead %s: webhook de mensagem repetido (%s)", m.lead_id, m.msg_id)
            return
    log.info("lead %s: mensagem pendente agendada (%r)", m.lead_id, m.texto[:80])
    _agendar(m.lead_id)


def _agendar(lead_id: int) -> None:
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        log.error("lead %s: sem event loop para agendar o Salesbot", lead_id)
        return
    t = _agendados.get(lead_id)
    if t and not t.done():
        t.cancel()  # nova mensagem reinicia a espera (agrupamento)
    _agendados[lead_id] = loop.create_task(_disparar_depois(lead_id))


async def _disparar_depois(lead_id: int) -> None:
    await asyncio.sleep(settings.agrupamento_segundos)
    inicio = _em_execucao.get(lead_id)
    if inicio and time.time() - inicio < settings.execucao_timeout_segundos:
        # Não descarta: o finally do atendimento pode ter perdido a corrida com esta mensagem.
        espera = max(1.0, settings.execucao_timeout_segundos - (time.time() - inicio) + 0.5)
        log.info("lead %s ainda em execução; nova tentativa de Salesbot em %.1fs", lead_id, espera)
        await asyncio.sleep(espera)
        if _em_execucao.get(lead_id) and time.time() - _em_execucao[lead_id] < settings.execucao_timeout_segundos:
            log.warning("lead %s: execução anterior não liberou; forçando novo disparo", lead_id)
            _em_execucao.pop(lead_id, None)
    if not _tem_pendentes(lead_id):
        log.info("lead %s: sem mensagens pendentes após a espera", lead_id)
        return
    try:
        if settings.tag_humano in await kommo.tags_do_lead(lead_id):
            log.warning(
                "lead %s: tag %r presente — IA não responde (remova a tag na Kommo)",
                lead_id, settings.tag_humano,
            )
            return
        _em_execucao[lead_id] = time.time()
        log.info("lead %s: iniciando Salesbot %s", lead_id, settings.kommo_bot_id)
        await kommo.iniciar_salesbot(lead_id)
    except Exception:
        _em_execucao.pop(lead_id, None)
        log.exception("falha ao iniciar o Salesbot para o lead %s", lead_id)


def _pendentes(lead_id: int) -> list[str]:
    with db.Sessao() as s:
        regs = s.scalars(select(db.MensagemPendente)
                         .where(db.MensagemPendente.lead_id == lead_id, db.MensagemPendente.processada.is_(False))
                         .order_by(db.MensagemPendente.id)).all()
        for r in regs:
            r.processada = True
        s.commit()
        return [r.texto for r in regs]


def _marcar_processadas(lead_id: int) -> None:
    _pendentes(lead_id)


# ---------- chamada do bloco Agente IA (widget_request) ----------
async def atender(lead_id: int, mensagem_bot: str, return_url: str) -> None:
    try:
        pendentes = _pendentes(lead_id)
        abertura = _consumir_abertura(lead_id)
        if pendentes:
            mensagens = pendentes
        elif abertura:
            await kommo.responder_no_chat(return_url, abertura, acao="responder")
            try:
                _registrar_saida(lead_id, abertura)
            except Exception:
                log.exception("primeira mensagem enviada, mas o histórico do lead %s não foi gravado", lead_id)
            return
        elif mensagem_bot:
            mensagens = [mensagem_bot]
        else:
            await kommo.responder_no_chat(return_url, None, acao="nada")
            return

        resp = await agente.responder(lead_id, mensagens)
        acao = "humano" if resp.transferir_motivo else "responder"
        await kommo.responder_no_chat(return_url, resp.texto, acao=acao)

        if resp.acordo:
            await kommo.nota(lead_id, f"Acordo fechado pela IA: {resp.acordo}")
            await _gravar_data_pg_entrada(lead_id, resp.acordo)
        await mover_funil(lead_id)
        if resp.transferir_motivo:
            await kommo.adicionar_tag(lead_id, settings.tag_humano)
            await kommo.nota(lead_id, f"IA transferiu para atendimento humano. Motivo: {resp.transferir_motivo}")
            await kommo.tarefa(lead_id, f"Assumir atendimento (IA): {resp.transferir_motivo}")
    except Exception:
        log.exception("falha ao atender o lead %s", lead_id)
        try:
            await kommo.responder_no_chat(return_url, agente.MSG_FALLBACK, acao="humano")
            await kommo.adicionar_tag(lead_id, settings.tag_humano)
            await kommo.tarefa(lead_id, "Assumir atendimento: falha no agente de IA")
        except Exception:
            log.exception("falha também no fallback do lead %s", lead_id)
    finally:
        _em_execucao.pop(lead_id, None)
        if _tem_pendentes(lead_id):
            _agendar(lead_id)  # cliente escreveu enquanto a IA respondia


def _em_andamento(lead_id: int) -> bool:
    agora_ts = time.time()
    for mapa in (_em_execucao, _template_em):
        inicio = mapa.get(lead_id)
        if inicio and agora_ts - inicio < settings.execucao_timeout_segundos:
            return True
    return False


def _instante(valor: str) -> datetime:
    if valor and valor.isdigit():
        return datetime.fromtimestamp(int(valor), timezone.utc)
    return db.agora()


def _ciente(momento: datetime) -> datetime:
    if momento.tzinfo is None:
        return momento.replace(tzinfo=timezone.utc)
    return momento


def _marcar_entrada(m: MensagemRecebida) -> None:
    with db.Sessao() as s:
        reg = s.get(db.LeadAtendido, m.lead_id)
        if not reg:
            return
        reg.ultima_entrada_em = _instante(m.criada_em)
        s.commit()


def _entrada_local_na_janela(lead_id: int) -> bool:
    with db.Sessao() as s:
        reg = s.get(db.LeadAtendido, lead_id)
        if not reg or not reg.ultima_entrada_em:
            return False
        limite = db.agora() - timedelta(hours=settings.janela_whatsapp_horas)
        return _ciente(reg.ultima_entrada_em) >= limite


async def iniciar_contato(lead_id: int) -> dict:
    """Dispara o Salesbot para o lead. Janela aberta: primeira mensagem. Fechada: template."""
    with db.Sessao() as s:
        reg = s.get(db.LeadAtendido, lead_id)
        if not reg or not reg.ativo:
            raise DisparoRecusado("lead fora das etapas da IA")
    if _em_andamento(lead_id):
        raise DisparoRecusado("já existe um disparo em andamento para este lead")
    if settings.tag_humano in await kommo.tags_do_lead(lead_id):
        raise DisparoRecusado("lead em atendimento humano")
    if not await repositorio.vincular_lead(lead_id):
        raise DisparoRecusado("lead fora da carteira de cobrança")

    desde = int((db.agora() - timedelta(hours=settings.janela_whatsapp_horas)).timestamp())
    remota = await kommo.cliente_escreveu_na_janela(lead_id, desde)
    janela_aberta = _entrada_local_na_janela(lead_id) or remota is True

    if janela_aberta:
        texto = texto_vigente("abertura")
        if not texto:
            raise DisparoRecusado("não há trecho vigente 'abertura' para a primeira mensagem", 422)
        with db.Sessao() as s:
            s.merge(db.Abertura(lead_id=lead_id, texto=texto, criada_em=db.agora()))
            s.commit()
        _em_execucao[lead_id] = time.time()
        try:
            await kommo.iniciar_salesbot(lead_id, settings.kommo_bot_id)
        except Exception:
            _em_execucao.pop(lead_id, None)
            _consumir_abertura(lead_id)
            raise
        await _nota(lead_id, "IA iniciou contato com mensagem livre (janela de 24h aberta).")
        return {"ok": True, "lead_id": lead_id, "modo": "mensagem"}

    if not settings.kommo_bot_template_id:
        raise DisparoRecusado(
            "janela de 24h fechada e KOMMO_BOT_TEMPLATE_ID não configurado", 422)
    _template_em[lead_id] = time.time()
    try:
        await kommo.iniciar_salesbot(lead_id, settings.kommo_bot_template_id)
    except Exception:
        _template_em.pop(lead_id, None)
        raise
    await _nota(lead_id, "IA iniciou contato pelo Salesbot de template (janela de 24h fechada).")
    return {"ok": True, "lead_id": lead_id, "modo": "template"}


async def _nota(lead_id: int, texto: str) -> None:
    try:
        await kommo.nota(lead_id, texto)
    except Exception:
        log.exception("nota de disparo não gravada no lead %s", lead_id)


def _consumir_abertura(lead_id: int) -> str | None:
    with db.Sessao() as s:
        reg = s.get(db.Abertura, lead_id)
        if not reg:
            return None
        texto = reg.texto
        s.delete(reg)
        s.commit()
        return texto


def _registrar_saida(lead_id: int, texto: str) -> None:
    with db.Sessao() as s:
        conv = s.get(db.Conversa, lead_id) or db.Conversa(
            lead_id=lead_id, historico=[], identidade_verificada=False, tentativas_identidade=0)
        hist = list(conv.historico or [])
        hist.append({"role": "assistant", "content": [{"type": "text", "text": texto}]})
        conv.historico = hist
        conv.atualizada_em = db.agora()
        s.add(conv)
        s.commit()


def _status_atual(lead_id: int) -> tuple[int | None, int | None]:
    with db.Sessao() as s:
        reg = s.get(db.LeadAtendido, lead_id)
        if not reg:
            return None, None
        return reg.status_id, reg.pipeline_id


async def mover_funil(lead_id: int) -> None:
    """Move a coluna depois da resposta, só com o estado já comprovado."""
    if not funil_config.configurado():
        return
    try:
        estado = estado_funil.carregar(lead_id)
        status_id, pipeline_id = _status_atual(lead_id)
        if status_id is None:
            dados = await kommo.lead(lead_id)
            status_id = dados.get("status_id")
            pipeline_id = dados.get("pipeline_id")
        resultado = await maquina.avaliar_e_mover(lead_id, estado, status_id, kommo)
        if resultado.movido and resultado.destino:
            atualizar_etapa(MudancaEtapa(
                lead_id=lead_id,
                pipeline_id=int(pipeline_id or funil_config.pipeline_id() or 0),
                status_id=funil_config.etapas()[resultado.destino],
            ))
    except Exception:
        log.exception("lead %s: falha ao movimentar o funil", lead_id)


async def confirmar_assinatura(lead_id: int, origem: str = "sistema de assinatura") -> dict:
    estado = estado_funil.carregar(lead_id)
    maquina.aplicar_contrato_assinado(estado, origem)
    estado_funil.salvar(lead_id, estado)
    await mover_funil(lead_id)
    return {"ok": True, "lead_id": lead_id}


async def _gravar_data_pg_entrada(lead_id: int, acordo: dict) -> None:
    campo = settings.campo_data_pg_entrada
    data = str(acordo.get("primeiro_vencimento") or "")
    if not campo or not data:
        return
    try:
        valor = int(datetime.fromisoformat(data).replace(tzinfo=timezone.utc).timestamp())
    except ValueError:
        valor = data
    try:
        await kommo.gravar_campo(lead_id, campo, valor)
    except Exception:
        log.exception("lead %s: campo Data pg entrada não gravado", lead_id)


def _tem_pendentes(lead_id: int) -> bool:
    with db.Sessao() as s:
        return s.scalar(select(db.MensagemPendente.id).where(
            db.MensagemPendente.lead_id == lead_id, db.MensagemPendente.processada.is_(False)).limit(1)) is not None
