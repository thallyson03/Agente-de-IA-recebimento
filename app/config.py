"""Configuração lida do arquivo .env (veja .env.example)."""
from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    # Kommo
    kommo_subdominio: str = "gtcrm"
    kommo_token: str = ""            # token de longa duração da integração "Agente IA"
    kommo_secret: str = ""           # chave secreta da integração (valida o JWT do widget)
    kommo_bot_id: int = 215531       # Salesbot que contém o bloco "Agente IA"
    kommo_bot_template_id: int = 0   # Salesbot do template aprovado; 0 = não configurado
    disparo_token: str = ""          # autoriza POST /disparo; vazio desliga o endpoint
    kommo_origens_permitidas: str = ""   # origens/canais aceitos, separados por vírgula (vazio = todos)
    etapas_ia: str = ""                  # IDs das colunas (status_id) atendidas pela IA, separados por vírgula
    tag_humano: str = "atendimento-humano"
    tarefa_responsavel_id: int | None = None  # usuário que recebe as tarefas de transbordo
    pipeline_id: int = 0
    etapa_intencao_regularizar: int = 0
    etapa_identificacao_interesse: int = 0
    etapa_em_contrato: int = 0
    etapa_negociacao_acordada: int = 0
    campo_data_pg_entrada: int = 0       # field_id do campo "Data pg entrada" na Kommo

    @field_validator("tarefa_responsavel_id", mode="before")
    @classmethod
    def tarefa_vazia(cls, valor):
        if valor is None or (isinstance(valor, str) and not valor.strip()):
            return None
        return valor

    @field_validator("kommo_bot_template_id", mode="before")
    @classmethod
    def template_vazio(cls, valor):
        if valor is None or (isinstance(valor, str) and not valor.strip()):
            return 0
        return valor

    @field_validator(
        "pipeline_id",
        "etapa_intencao_regularizar",
        "etapa_identificacao_interesse",
        "etapa_em_contrato",
        "etapa_negociacao_acordada",
        "campo_data_pg_entrada",
        mode="before",
    )
    @classmethod
    def id_vazio(cls, valor):
        if valor is None or (isinstance(valor, str) and not valor.strip()):
            return 0
        return valor

    # IA (Groq — API OpenAI-compatível, com free tier)
    groq_api_key: str = ""
    groq_base_url: str = "https://api.groq.com/openai/v1"
    # Free tier atual: openai/gpt-oss-120b | openai/gpt-oss-20b | qwen/qwen3.8-27b
    modelo: str = "openai/gpt-oss-120b"
    modelo_temperatura: float = 0.7
    midia_habilitada: bool = True                     # transcreve áudio e descreve imagem
    modelo_transcricao: str = "whisper-large-v3-turbo"
    modelo_visao: str = "qwen/qwen3.8-27b"
    max_iteracoes_ferramentas: int = 6
    historico_max_mensagens: int = 40

    # Simulação de negociação
    # local = faixas em app/negociacao/regras.py, enquanto a API da empresa não existe
    # api   = API do sistema da empresa (contrato HTTP ainda não definido)
    simulacao_provedor: str = "local"
    simulacao_api_url: str = ""

    # Diretrizes de condução (chunks no banco)
    diretrizes_max_chunks: int = 8

    # Infra
    database_url: str = "sqlite:///./agente.db"
    agrupamento_segundos: float = 8.0     # espera para juntar mensagens seguidas
    execucao_timeout_segundos: int = 90   # libera o lead se o bot não chamar de volta
    janela_whatsapp_horas: int = 24


settings = Settings()


def lista(valor: str) -> list[str]:
    return [v.strip() for v in valor.split(",") if v.strip()]
