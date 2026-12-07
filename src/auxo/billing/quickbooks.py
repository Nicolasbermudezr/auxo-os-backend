"""Cliente HTTP mínimo de QuickBooks Online (OAuth 2.0 + Accounting API v3).

Referencias (código oficial de Intuit, revisado 2026-12-05): intuit/oauth-pythonclient, intuit/oauth-jsclient y
ej2/python-quickbooks.
- Autorización: https://appcenter.intuit.com/connect/oauth2 (response_type=code, scope
  com.intuit.quickbooks.accounting, state). El callback trae code, state y realmId.
- Tokens: POST https://oauth.platform.intuit.com/oauth2/v1/tokens/bearer con Basic(client_id:client_secret),
  form urlencoded. El access token dura 1 h; el refresh token ROTA en cada renovación (el anterior vence 24 h
  después), así que siempre se guarda el último.
- API: {base}/company/{realmId}/{entidad}?minorversion=75. Consultas: POST .../query con el SQL como texto.
- Errores: {"Fault": {"Error": [{"Message", "Detail", "code"}]}}; el encabezado intuit_tid sirve para soporte.

Nada de este módulo registra tokens, secretos ni montos: solo intuit_tid y códigos de error.
"""

from __future__ import annotations

import base64
import logging
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

import requests
from django.conf import settings
from rest_framework import status

from auxo.core.errors import ProblemError

log = logging.getLogger(__name__)


class NotConfigured(ProblemError):
    def __init__(self) -> None:
        super().__init__(
            "quickbooks-not-configured",
            "QuickBooks no está configurado",
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Faltan las credenciales de QuickBooks en el backend (.env.quickbooks o el gestor de secretos).",
        )


class QuickBooksError(ProblemError):
    """Fallo al hablar con QuickBooks. El detalle es para Dirección; nunca incluye tokens."""

    def __init__(self, detail: str, *, auth: bool = False) -> None:
        self.auth = auth
        super().__init__("quickbooks-error", "QuickBooks rechazó la operación", status.HTTP_502_BAD_GATEWAY, detail)


def cfg() -> dict[str, Any]:
    conf: dict[str, Any] = settings.AUXO_QUICKBOOKS
    if not (conf["CLIENT_ID"] and conf["CLIENT_SECRET"] and conf["REDIRECT_URI"] and conf["TOKEN_ENCRYPTION_KEY"]):
        raise NotConfigured()
    return conf


def is_configured() -> bool:
    try:
        cfg()
    except NotConfigured:
        return False
    return True


# --- OAuth -----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Tokens:
    access_token: str
    refresh_token: str
    expires_in: int
    refresh_expires_in: int | None


def authorization_url(state: str) -> str:
    conf = cfg()
    params = {
        "client_id": conf["CLIENT_ID"],
        "redirect_uri": conf["REDIRECT_URI"],
        "response_type": "code",
        "scope": conf["SCOPE"],
        "state": state,
    }
    return f"{conf['AUTHORIZATION_ENDPOINT']}?{urlencode(params)}"


def _basic(conf: dict[str, Any]) -> str:
    raw = f"{conf['CLIENT_ID']}:{conf['CLIENT_SECRET']}".encode()
    return "Basic " + base64.b64encode(raw).decode()


def _token_request(data: dict[str, str]) -> Tokens:
    conf = cfg()
    try:
        response = requests.post(
            conf["TOKEN_ENDPOINT"],
            data=data,
            headers={
                "Authorization": _basic(conf),
                "Accept": "application/json",
                "Content-Type": "application/x-www-form-urlencoded",
            },
            timeout=conf["HTTP_TIMEOUT"],
        )
    except requests.RequestException as exc:
        raise QuickBooksError("No se pudo contactar a QuickBooks. Inténtalo de nuevo.") from exc
    if response.status_code != 200:
        error = _safe_json(response).get("error", "")
        log.warning("qbo_token_rejected", extra={"status": response.status_code, "error": error, **_tid(response)})
        raise QuickBooksError(
            "QuickBooks rechazó la autorización; vuelve a conectar la cuenta.", auth=error == "invalid_grant"
        )
    body = _safe_json(response)
    refresh_expires = body.get("x_refresh_token_expires_in")
    try:
        return Tokens(
            access_token=str(body["access_token"]),
            refresh_token=str(body["refresh_token"]),
            expires_in=int(body.get("expires_in", 3600)),
            refresh_expires_in=int(refresh_expires) if refresh_expires else None,
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise QuickBooksError("Respuesta de QuickBooks inesperada al obtener los tokens.") from exc


def exchange_code(code: str) -> Tokens:
    return _token_request({"grant_type": "authorization_code", "code": code, "redirect_uri": cfg()["REDIRECT_URI"]})


def refresh(refresh_token: str) -> Tokens:
    return _token_request({"grant_type": "refresh_token", "refresh_token": refresh_token})


def revoke(token: str) -> None:
    """Revoca en Intuit (mejor esfuerzo: al desconectar, los tokens se borran de la base igual)."""
    conf = cfg()
    try:
        requests.post(
            conf["REVOKE_ENDPOINT"],
            json={"token": token},
            headers={"Authorization": _basic(conf), "Accept": "application/json"},
            timeout=conf["HTTP_TIMEOUT"],
        )
    except requests.RequestException:
        log.warning("qbo_revoke_unreachable")


# --- Accounting API --------------------------------------------------------------------------------


def _tid(response: requests.Response) -> dict[str, str]:
    return {"intuit_tid": response.headers.get("intuit_tid", "")}


def _safe_json(response: requests.Response) -> dict[str, Any]:
    try:
        data = response.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _fault_message(body: dict[str, Any]) -> str:
    fault = body.get("Fault") or body.get("fault") or {}
    errors = fault.get("Error") or fault.get("error") or []
    if errors and isinstance(errors, list) and isinstance(errors[0], dict):
        first = errors[0]
        return str(first.get("Detail") or first.get("Message") or "")[:300]
    return ""


class Api:
    """Llamadas a la compañía `realm_id` con un access token vigente (lo renueva services.py)."""

    def __init__(self, realm_id: str, access_token: str) -> None:
        self.realm_id = realm_id
        self.access_token = access_token
        self.conf = cfg()

    def _url(self, path: str) -> str:
        return f"{self.conf['API_BASE']}/company/{self.realm_id}/{path}"

    def _send(
        self, method: str, path: str, *, json_body: Any = None, text_body: str | None = None, params: dict[str, str]
    ) -> dict[str, Any]:
        headers = {"Authorization": f"Bearer {self.access_token}", "Accept": "application/json"}
        if text_body is not None:
            headers["Content-Type"] = "application/text"
        try:
            response = requests.request(
                method,
                self._url(path),
                params={"minorversion": self.conf["MINOR_VERSION"], **params},
                json=json_body,
                data=text_body.encode() if text_body is not None else None,
                headers=headers,
                timeout=self.conf["HTTP_TIMEOUT"],
            )
        except requests.RequestException as exc:
            raise QuickBooksError("No se pudo contactar a QuickBooks. Inténtalo de nuevo.") from exc
        body = _safe_json(response)
        if response.status_code == 401:
            log.warning("qbo_unauthorized", extra=_tid(response))
            raise QuickBooksError("QuickBooks no aceptó la sesión; vuelve a conectar la cuenta.", auth=True)
        if response.status_code >= 400 or "Fault" in body:
            message = _fault_message(body)
            log.warning(
                "qbo_request_failed",
                extra={"status": response.status_code, "path": path.split("/")[0], **_tid(response)},
            )
            raise QuickBooksError(message or f"QuickBooks respondió con error {response.status_code}.")
        return body

    def query(self, sql: str) -> dict[str, Any]:
        result = self._send("POST", "query", text_body=sql, params={})
        return dict(result.get("QueryResponse") or {})

    def get(self, entity: str, entity_id: str) -> dict[str, Any]:
        return self._send("GET", f"{entity.lower()}/{entity_id}", params={})

    def create(self, entity: str, payload: dict[str, Any], *, request_id: str = "") -> dict[str, Any]:
        # `requestid` hace idempotente el reintento (misma operación, mismo id → no se duplica la factura).
        params = {"requestid": request_id} if request_id else {}
        return self._send("POST", entity.lower(), json_body=payload, params=params)


def quote(value: str) -> str:
    """Literal para el SQL de QuickBooks: comillas simples, con la comilla interna escapada con barra."""
    return "'" + value.replace("\\", "\\\\").replace("'", "\\'") + "'"
