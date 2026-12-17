"""Valida o token JWT que a Kommo envia no widget_request (assinado com a chave secreta da integração)."""
import logging

import jwt

from app.config import settings

log = logging.getLogger("kommo.auth")


def token_valido(token: str) -> bool:
    if not settings.kommo_secret:
        return True  # ambiente de desenvolvimento sem chave configurada
    if not token:
        log.warning("widget_request sem campo token")
        return False
    try:
        jwt.decode(
            token,
            settings.kommo_secret,
            algorithms=["HS256"],
            options={"verify_aud": False},
        )
        return True
    except jwt.ExpiredSignatureError:
        log.warning("JWT da Kommo expirado")
    except jwt.InvalidSignatureError:
        log.warning(
            "assinatura JWT inválida (KOMMO_SECRET não bate com a integração do widget); "
            "segredo no container tem %s caracteres",
            len(settings.kommo_secret),
        )
    except jwt.PyJWTError as e:
        log.warning("JWT da Kommo rejeitado: %s", e.__class__.__name__)
    return False
