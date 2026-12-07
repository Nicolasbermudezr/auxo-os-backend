"""Verificación de la aserción de servicio web → api.

`web` firma un JWT ES256 de vida corta (en AWS, con una clave asimétrica de KMS que nunca sale
de KMS). `api` solo acepta peticiones con una aserción válida: así, aunque alguien alcanzara
la red privada, no podría invocar el api sin la identidad de `web`.
"""

from __future__ import annotations

from functools import lru_cache
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric.ec import EllipticCurvePublicKey
from cryptography.hazmat.primitives.serialization import load_pem_public_key
from django.conf import settings

_MAX_LIFETIME_SECONDS = 600


@lru_cache(maxsize=4)
def _public_key(pem: str) -> EllipticCurvePublicKey:
    key = load_pem_public_key(pem.encode())
    if not isinstance(key, EllipticCurvePublicKey):
        raise ValueError("La clave de servicio debe ser EC P-256")
    return key


def verify(token: str) -> dict[str, Any] | None:
    cfg: dict[str, Any] = settings.AUXO_SERVICE_ASSERTION
    if not token or not cfg["PUBLIC_KEY_PEM"]:
        return None
    try:
        claims: dict[str, Any] = jwt.decode(
            token,
            key=_public_key(cfg["PUBLIC_KEY_PEM"]),
            algorithms=cfg["ALGORITHMS"],
            audience=cfg["AUDIENCE"],
            issuer=cfg["ISSUER"],
            leeway=cfg["LEEWAY_SECONDS"],
            options={"require": ["exp", "iat", "iss", "aud"]},
        )
    except jwt.PyJWTError:
        return None
    if int(claims["exp"]) - int(claims["iat"]) > _MAX_LIFETIME_SECONDS:
        return None
    return claims
