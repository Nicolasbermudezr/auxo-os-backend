"""Cifrado de tokens de integraciones guardados en la base (AES-256-GCM): QuickBooks, Google Drive.

La llave de cada integración vive solo en el entorno del backend. El dato asociado (AAD) liga cada token a su
dueño (sociedad, persona) y tipo: un token copiado a otra fila no se puede descifrar.
"""

from __future__ import annotations

import base64
import binascii
import os

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

_VERSION = "v1"


class TokenCipherError(Exception):
    pass


def _key(raw: str) -> bytes:
    try:
        key = base64.b64decode(raw, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise TokenCipherError("La llave de cifrado de tokens no es base64 válido.") from exc
    if len(key) != 32:
        raise TokenCipherError("La llave de cifrado de tokens debe tener 32 bytes.")
    return key


def encrypt(raw_key: str, plaintext: str, context: str) -> str:
    nonce = os.urandom(12)
    sealed = AESGCM(_key(raw_key)).encrypt(nonce, plaintext.encode(), context.encode())
    return f"{_VERSION}:{base64.b64encode(nonce + sealed).decode()}"


def decrypt(raw_key: str, token: str, context: str) -> str:
    version, _, payload = token.partition(":")
    if version != _VERSION:
        raise TokenCipherError("Formato de token cifrado desconocido.")
    try:
        data = base64.b64decode(payload, validate=True)
        return AESGCM(_key(raw_key)).decrypt(data[:12], data[12:], context.encode()).decode()
    except (binascii.Error, ValueError, InvalidTag) as exc:
        raise TokenCipherError("No se pudo descifrar el token (¿cambió la llave?).") from exc
