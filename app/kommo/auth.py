"""Valida o token JWT que a Kommo envia no widget_request (assinado com a chave secreta da integração)."""
import logging

import jwt

from app.config import settings

log = logging.getLogger("kommo.auth")

# Documentação Kommo cita HS256; aceitamos a família HMAC por se a conta usar outra variante.
_ALGORITMOS = ["HS256", "HS384", "HS512"]


def token_valido(token: str) -> bool:
    if not settings.kommo_secret:
        return True  # ambiente de desenvolvimento sem chave configurada
    token = (token or "").strip()
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    if not token:
        log.warning("widget_request sem campo token")
        return False

    try:
        cabecalho = jwt.get_unverified_header(token)
    except jwt.PyJWTError as e:
        log.warning(
            "token não é JWT legível (%s); partes=%s prefixo=%r",
            e.__class__.__name__,
            token.count(".") + 1 if token else 0,
            token[:24],
        )
        return False

    alg = cabecalho.get("alg")
    if alg not in _ALGORITMOS:
        log.warning("JWT da Kommo com alg=%r (aceitos: %s)", alg, ", ".join(_ALGORITMOS))
        return False

    try:
        jwt.decode(
            token,
            settings.kommo_secret,
            algorithms=_ALGORITMOS,
            options={"verify_aud": False},
        )
        return True
    except jwt.ExpiredSignatureError:
        log.warning("JWT da Kommo expirado")
    except jwt.InvalidSignatureError:
        log.warning(
            "assinatura JWT inválida (KOMMO_SECRET não bate com a integração do widget); "
            "alg=%s segredo no container tem %s caracteres",
            alg,
            len(settings.kommo_secret),
        )
    except jwt.PyJWTError as e:
        log.warning("JWT da Kommo rejeitado: %s (alg=%s)", e.__class__.__name__, alg)
    return False
