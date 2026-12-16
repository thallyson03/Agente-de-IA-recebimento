# Imagem multi-arquitetura: amd64 e ARM (Oracle Cloud Free Tier Ampere A1).
# Um processo só: o agrupamento de mensagens vive em memória.
FROM python:3.12-slim-bookworm

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PORT=8000 \
    DATABASE_URL=sqlite:////data/agente.db

WORKDIR /app

RUN apt-get update \
    && apt-get install -y --no-install-recommends gosu \
    && rm -rf /var/lib/apt/lists/* \
    && useradd --create-home --uid 1000 app \
    && mkdir -p /data \
    && chown app:app /data

COPY requirements.txt .
RUN pip install -r requirements.txt

COPY app ./app

EXPOSE 8000

HEALTHCHECK --interval=30s --timeout=5s --start-period=25s --retries=3 \
    CMD python -c "import os,urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/saude' % os.environ.get('PORT','8000'), timeout=3)"

# O volume do Coolify em /data pode chegar como root. Ajusta e sobe um worker só,
# atrás do proxy (Traefik) do Coolify.
CMD ["sh", "-c", "mkdir -p /data && chown app:app /data && exec gosu app uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000} --workers 1 --proxy-headers --forwarded-allow-ips=*"]
