"""Persistência do estado do funil na conversa do lead."""
from app import db
from app.funil.regras import EstadoFunil


def carregar(lead_id: int) -> EstadoFunil:
    with db.Sessao() as s:
        conv = s.get(db.Conversa, lead_id)
        estado = EstadoFunil.de_dict(conv.estado_funil if conv else None)
        if conv and conv.identidade_verificada:
            estado.identidade_confirmada = True
            estado.evidencias.setdefault("identidade", "CPF conferido")
        return estado


def salvar(lead_id: int, estado: EstadoFunil) -> None:
    with db.Sessao() as s:
        conv = s.get(db.Conversa, lead_id) or db.Conversa(
            lead_id=lead_id, historico=[], identidade_verificada=False, tentativas_identidade=0)
        conv.estado_funil = estado.para_dict()
        if estado.identidade_confirmada:
            conv.identidade_verificada = True
        conv.atualizada_em = db.agora()
        s.add(conv)
        s.commit()
