"""Chamadas à API da Kommo."""
import logging
import time

import httpx

from app.config import settings

log = logging.getLogger("kommo")


class Kommo:
    def __init__(self) -> None:
        self.base = f"https://{settings.kommo_subdominio}.kommo.com"
        self.headers = {"Authorization": f"Bearer {settings.kommo_token}"}

    async def _req(self, metodo: str, url: str, **kw) -> httpx.Response:
        async with httpx.AsyncClient(timeout=20, headers=self.headers) as c:
            r = await c.request(metodo, url if url.startswith("http") else self.base + url, **kw)
            r.raise_for_status()
            return r

    # ---------- leitura ----------
    async def lead(self, lead_id: int) -> dict:
        r = await self._req("GET", f"/api/v4/leads/{lead_id}", params={"with": "contacts"})
        return r.json()

    async def tags_do_lead(self, lead_id: int) -> list[str]:
        lead = await self.lead(lead_id)
        return [t["name"] for t in lead.get("_embedded", {}).get("tags", [])]

    async def telefones_do_lead(self, lead_id: int) -> list[str]:
        """Telefones dos contatos ligados ao lead, para cruzar com a carteira."""
        lead = await self.lead(lead_id)
        telefones: list[str] = []
        for contato in lead.get("_embedded", {}).get("contacts", []) or []:
            cid = contato.get("id")
            if not cid:
                continue
            r = await self._req("GET", f"/api/v4/contacts/{cid}")
            dados = r.json()
            for campo in dados.get("custom_fields_values") or []:
                codigo = (campo.get("field_code") or "").upper()
                nome = (campo.get("field_name") or "").lower()
                if codigo != "PHONE" and "phone" not in nome and "telefone" not in nome and "celular" not in nome:
                    continue
                for item in campo.get("values") or []:
                    if item.get("value"):
                        telefones.append(str(item["value"]))
        return telefones

    async def sondar_anexo(self, link: str) -> dict[str, str]:
        """Testa se o link do anexo baixa sem token e com token, lendo só os cabeçalhos."""
        host = httpx.URL(link).host
        tentativas = {"sem_token": {}}
        # O token só vai para domínios da própria Kommo.
        if host == "kommo.com" or host.endswith(".kommo.com"):
            tentativas["com_token"] = self.headers
        saida: dict[str, str] = {}
        async with httpx.AsyncClient(timeout=15, follow_redirects=True) as c:
            for nome, headers in tentativas.items():
                try:
                    async with c.stream("GET", link, headers=headers) as r:
                        saida[nome] = (
                            f"{r.status_code} {r.headers.get('content-type', '?')} "
                            f"{r.headers.get('content-length', '?')}B"
                        )
                except Exception as e:
                    saida[nome] = f"erro {type(e).__name__}"
        return saida

    # ---------- Salesbot ----------
    async def iniciar_salesbot(self, lead_id: int, bot_id: int | None = None) -> None:
        """Dispara um Salesbot no lead. Documentação: POST /api/v4/bots/{id}/run."""
        bot = settings.kommo_bot_id if bot_id is None else bot_id
        await self._req("POST", f"/api/v4/bots/{bot}/run", json={
            "entity_id": lead_id,
            "entity_type": "leads",
        })

    async def cliente_escreveu_na_janela(self, lead_id: int, desde_unix: int) -> bool | None:
        """True se a Kommo tem mensagem recebida do cliente desde `desde_unix`. None se a consulta falhar."""
        try:
            r = await self._req("GET", "/api/v4/events", params={
                "filter[entity]": "lead",
                "filter[entity_id]": str(lead_id),
                "filter[type]": "incoming_chat_message",
                "filter[created_at][from]": desde_unix,
                "limit": 1,
            })
        except Exception:
            log.warning("não foi possível consultar a janela do lead %s na Kommo", lead_id)
            return None
        if r.status_code == 204 or not r.content:
            return False
        try:
            eventos = r.json().get("_embedded", {}).get("events") or []
        except Exception:
            return None
        return bool(eventos)

    async def responder_no_chat(self, return_url: str, texto: str | None, acao: str = "responder") -> None:
        """Devolve a resposta ao bloco Agente IA (widget 1.0.4).
        O bloco envia {{json.resposta}} no chat quando tem_resposta = "1"."""
        corpo = {
            "data": {
                "acao": acao,
                "resposta": (texto or "").strip(),
                "tem_resposta": "1" if texto and texto.strip() else "0",
            }
        }
        try:
            await self._req("POST", return_url, json=corpo)
        except httpx.HTTPStatusError as e:
            # continue_id já consumido (dois widget_request) ou payload rejeitado
            detalhe = (e.response.text or "")[:300]
            log.error("continue Salesbot %s: %s %s", e.response.status_code, return_url, detalhe)
            if e.response.status_code == 400 and acao in ("responder", "humano", "nada"):
                return
            raise

    # ---------- escrita no lead ----------
    async def adicionar_tag(self, lead_id: int, tag: str) -> None:
        await self._req("PATCH", "/api/v4/leads", json=[{"id": lead_id, "tags_to_add": [{"name": tag}]}])

    async def mover_etapa(self, lead_id: int, status_id: int, pipeline_id: int | None = None) -> None:
        dados = {"id": lead_id, "status_id": status_id}
        if pipeline_id:
            dados["pipeline_id"] = pipeline_id
        await self._req("PATCH", "/api/v4/leads", json=[dados])

    async def gravar_campo(self, lead_id: int, field_id: int, valor) -> None:
        if not field_id:
            return
        await self._req("PATCH", "/api/v4/leads", json=[{
            "id": lead_id,
            "custom_fields_values": [{"field_id": field_id, "values": [{"value": valor}]}],
        }])

    async def nota(self, lead_id: int, texto: str) -> None:
        await self._req("POST", f"/api/v4/leads/{lead_id}/notes",
                        json=[{"note_type": "common", "params": {"text": texto}}])

    async def tarefa(self, lead_id: int, texto: str, prazo_minutos: int = 30) -> None:
        t = {"text": texto, "complete_till": int(time.time()) + prazo_minutos * 60,
             "entity_id": lead_id, "entity_type": "leads"}
        if settings.tarefa_responsavel_id:
            t["responsible_user_id"] = settings.tarefa_responsavel_id
        await self._req("POST", "/api/v4/tasks", json=[t])


kommo = Kommo()
