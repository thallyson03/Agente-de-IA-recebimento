"""Banco de dados: conversas, mensagens pendentes, leads atendidos, propostas e acordos.

Começa em SQLite; em produção troque DATABASE_URL para Postgres
(postgresql+psycopg://usuario:senha@host/banco).
"""
from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, Float, Integer, String, Text, UniqueConstraint, create_engine, inspect, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, sessionmaker

from app.config import settings

engine = create_engine(settings.database_url, future=True)
Sessao = sessionmaker(bind=engine, expire_on_commit=False)


def agora() -> datetime:
    return datetime.now(timezone.utc)


class Base(DeclarativeBase):
    pass


class LeadAtendido(Base):
    """Leads que estão nas etapas do funil atendidas pela IA (alimentado pelo webhook de etapa)."""
    __tablename__ = "leads_atendidos"
    lead_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    pipeline_id: Mapped[int | None] = mapped_column(Integer)
    status_id: Mapped[int | None] = mapped_column(Integer)
    ativo: Mapped[bool] = mapped_column(Boolean, default=True)
    atualizado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=agora)
    ultima_entrada_em: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MensagemPendente(Base):
    """Mensagens do cliente aguardando a próxima resposta da IA (agrupamento)."""
    __tablename__ = "mensagens_pendentes"
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    msg_id: Mapped[str] = mapped_column(String(120), unique=True)   # idempotência
    lead_id: Mapped[int] = mapped_column(Integer, index=True)
    texto: Mapped[str] = mapped_column(Text)
    processada: Mapped[bool] = mapped_column(Boolean, default=False)
    criada_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=agora)


class Conversa(Base):
    """Histórico da conversa com a IA e estado (identidade verificada etc.)."""
    __tablename__ = "conversas"
    lead_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    historico: Mapped[list] = mapped_column(JSON, default=list)
    identidade_verificada: Mapped[bool] = mapped_column(Boolean, default=False)
    tentativas_identidade: Mapped[int] = mapped_column(Integer, default=0)
    estado_funil: Mapped[dict] = mapped_column(JSON, default=dict)
    diagnostico: Mapped[dict] = mapped_column(JSON, default=dict)
    atualizada_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=agora)


class Proposta(Base):
    """Proposta devolvida pelo simulador (nunca calculada pela IA) e só fechada pelo id."""
    __tablename__ = "propostas"
    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    lead_id: Mapped[int] = mapped_column(Integer, index=True)
    referencia_externa: Mapped[str | None] = mapped_column(String(80), nullable=True)  # id da simulação na API da empresa
    contrato: Mapped[str] = mapped_column(String(60))
    valor_atualizado: Mapped[float] = mapped_column(Float)
    desconto_percentual: Mapped[float] = mapped_column(Float)
    valor_acordo: Mapped[float] = mapped_column(Float)
    entrada: Mapped[float] = mapped_column(Float)
    parcelas: Mapped[int] = mapped_column(Integer)
    valor_parcela: Mapped[float] = mapped_column(Float)
    primeiro_vencimento: Mapped[str] = mapped_column(String(10))
    status: Mapped[str] = mapped_column(String(20), default="simulada")  # simulada | fechada | expirada
    criada_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=agora)


class ChunkDiretriz(Base):
    """Trecho vigente de norma ou diretriz de condução. A IA só cita o que está aqui."""
    __tablename__ = "chunks_diretriz"
    __table_args__ = (UniqueConstraint("codigo", "parte"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    codigo: Mapped[str] = mapped_column(String(80), index=True)
    parte: Mapped[int] = mapped_column(Integer, default=1)
    titulo: Mapped[str] = mapped_column(String(160))
    texto: Mapped[str] = mapped_column(Text)
    temas: Mapped[list] = mapped_column(JSON, default=list)
    fixo: Mapped[bool] = mapped_column(Boolean, default=False)  # entra em todo turno
    vigente: Mapped[bool] = mapped_column(Boolean, default=True)
    atualizado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=agora)


class Acordo(Base):
    __tablename__ = "acordos"
    id: Mapped[str] = mapped_column(String(60), primary_key=True)   # id devolvido pelo sistema de cobrança
    proposta_id: Mapped[str] = mapped_column(String(36))
    lead_id: Mapped[int] = mapped_column(Integer, index=True)
    dados: Mapped[dict] = mapped_column(JSON)
    criado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=agora)


class Abertura(Base):
    """Primeira mensagem gravada, à espera de o Salesbot chamar o agente."""
    __tablename__ = "aberturas"
    lead_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    texto: Mapped[str] = mapped_column(Text)
    criada_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=agora)


class ClienteCarteira(Base):
    """Cliente da base de cobrança. O lead da Kommo é vinculado pelo telefone."""
    __tablename__ = "clientes_carteira"
    cpf: Mapped[str] = mapped_column(String(11), primary_key=True)
    nome: Mapped[str] = mapped_column(String(160), default="")
    telefone: Mapped[str] = mapped_column(String(20), default="", index=True)
    lead_id: Mapped[int | None] = mapped_column(Integer, unique=True, nullable=True)
    atualizado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=agora)


class DividaCarteira(Base):
    """Contrato em atraso importado da planilha de cobrança."""
    __tablename__ = "dividas_carteira"
    __table_args__ = (UniqueConstraint("cpf", "contrato"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    cpf: Mapped[str] = mapped_column(String(11), index=True)
    contrato: Mapped[str] = mapped_column(String(60))
    descricao: Mapped[str] = mapped_column(String(160), default="")
    valor_original: Mapped[float] = mapped_column(Float)
    valor_atualizado: Mapped[float] = mapped_column(Float)
    dias_atraso: Mapped[int] = mapped_column(Integer)
    vencimento_original: Mapped[str] = mapped_column(String(10), default="")
    atualizado_em: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=agora)


def criar_tabelas() -> None:
    Base.metadata.create_all(engine)
    if "conversas" not in inspect(engine).get_table_names():
        return
    colunas = {c["name"] for c in inspect(engine).get_columns("conversas")}
    faltando = [nome for nome in ("estado_funil", "diagnostico") if nome not in colunas]
    if faltando:
        with engine.begin() as conn:
            for nome in faltando:
                conn.execute(text(f"ALTER TABLE conversas ADD COLUMN {nome} JSON"))
