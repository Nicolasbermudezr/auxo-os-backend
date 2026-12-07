from __future__ import annotations

import ipaddress

from rest_framework.request import Request


def client_ip(request: Request) -> str | None:
    """IP del usuario final, reenviada por `web`. Solo se confía en ella si la identidad de servicio es válida."""
    if not getattr(request, "_auxo_service_verified", False):
        return None
    value = request.META.get("HTTP_X_AUXO_CLIENT_IP", "").strip()
    try:
        return str(ipaddress.ip_address(value))
    except ValueError:
        return None


def user_agent(request: Request) -> str:
    return request.META.get("HTTP_X_AUXO_CLIENT_UA", "")[:256]
