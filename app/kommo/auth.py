"""Valida o token JWT que a Kommo envia no widget_request (assinado com a chave secreta da integração)."""
import jwt

from app.config import settings


def token_valido(token: str) -> bool:
    if not settings.kommo_secret:
        return True  # ambiente de desenvolvimento sem chave configurada
    try:
        jwt.decode(token, settings.kommo_secret, algorithms=["HS256"], options={"verify_aud": False})
        return True
    except jwt.PyJWTError:
        return False
