"""Cliente HTTP mínimo de Google (OAuth 2.0 + Drive API v3) para la documentación de proyectos.

- Autorización: accounts.google.com/o/oauth2/v2/auth con `access_type=offline` y `prompt=consent` (así Google
  entrega refresh token) y `include_granted_scopes=true`. Scopes: `drive.file` (solo archivos que AUXO crea o
  que la persona elige en el selector), `openid` y `email` (para verificar el dominio de la cuenta).
- Tokens: POST oauth2.googleapis.com/token (form). El access token dura 1 h; la renovación no rota el refresh.
- Drive: files.get, files.export (Google Docs → HTML), subida multipart que convierte HTML en Google Doc, y
  permissions.create para compartir con el equipo del proyecto (sin correo de aviso).

Nada de este módulo registra tokens, secretos ni contenido de documentos.
"""

from __future__ import annotations

import json
import logging
import secrets
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote, urlencode

import requests
from django.conf import settings
from rest_framework import status

from auxo.core.errors import ProblemError

log = logging.getLogger(__name__)

DRIVE_FILE_SCOPE = "https://www.googleapis.com/auth/drive.file"
GOOGLE_DOC = "application/vnd.google-apps.document"
FILE_FIELDS = "id,name,mimeType,webViewLink,iconLink,trashed"


class NotConfigured(ProblemError):
    def __init__(self) -> None:
        super().__init__(
            "google-drive-not-configured",
            "Google Drive no está configurado",
            status.HTTP_503_SERVICE_UNAVAILABLE,
            "Faltan las credenciales de Google en el backend (.env.google o el gestor de secretos).",
        )


class GoogleError(ProblemError):
    """Fallo al hablar con Google. `auth=True`: la conexión de la persona ya no sirve (hay que reconectar)."""

    def __init__(self, detail: str, *, auth: bool = False, code: int = status.HTTP_502_BAD_GATEWAY) -> None:
        self.auth = auth
        super().__init__("google-drive-error", "Google Drive rechazó la operación", code, detail)


def cfg() -> dict[str, Any]:
    conf: dict[str, Any] = settings.AUXO_GOOGLE_DRIVE
    if not (conf["CLIENT_ID"] and conf["CLIENT_SECRET"] and conf["REDIRECT_URI"] and conf["TOKEN_ENCRYPTION_KEY"]):
        raise NotConfigured()
    return conf


def is_configured() -> bool:
    try:
        cfg()
    except NotConfigured:
        return False
    return True


def picker_configured() -> bool:
    conf: dict[str, Any] = settings.AUXO_GOOGLE_DRIVE
    return is_configured() and bool(conf["PICKER_API_KEY"] and conf["APP_ID"])


# --- OAuth -----------------------------------------------------------------------------------------


@dataclass(frozen=True)
class Tokens:
    access_token: str
    refresh_token: str  # Vacío en una renovación (Google no lo rota): se conserva el guardado.
    expires_in: int
    scopes: str


def authorization_url(state: str, login_hint: str = "") -> str:
    conf = cfg()
    params = {
        "client_id": conf["CLIENT_ID"],
        "redirect_uri": conf["REDIRECT_URI"],
        "response_type": "code",
        "scope": " ".join(conf["SCOPES"]),
        "state": state,
        "access_type": "offline",
        "prompt": "consent",
        "include_granted_scopes": "true",
    }
    domains = conf["ALLOWED_DOMAINS"]
    if len(domains) == 1:
        params["hd"] = domains[0]  # Sugerencia a Google; la verificación real se hace con el correo devuelto.
    if login_hint:
        params["login_hint"] = login_hint
    return f"{conf['AUTHORIZATION_ENDPOINT']}?{urlencode(params)}"


def _safe_json(response: requests.Response) -> dict[str, Any]:
    try:
        data = response.json()
    except ValueError:
        return {}
    return data if isinstance(data, dict) else {}


def _token_request(data: dict[str, str]) -> Tokens:
    conf = cfg()
    payload = {"client_id": conf["CLIENT_ID"], "client_secret": conf["CLIENT_SECRET"], **data}
    try:
        response = requests.post(
            conf["TOKEN_ENDPOINT"], data=payload, headers={"Accept": "application/json"}, timeout=conf["HTTP_TIMEOUT"]
        )
    except requests.RequestException as exc:
        raise GoogleError("No se pudo contactar a Google. Inténtalo de nuevo.") from exc
    body = _safe_json(response)
    if response.status_code != 200:
        error = str(body.get("error", ""))
        log.warning("google_token_rejected", extra={"status": response.status_code, "error": error})
        raise GoogleError(
            "Google rechazó la autorización; vuelve a conectar tu cuenta.", auth=error in {"invalid_grant", ""}
        )
    try:
        return Tokens(
            access_token=str(body["access_token"]),
            refresh_token=str(body.get("refresh_token") or ""),
            expires_in=int(body.get("expires_in", 3600)),
            scopes=str(body.get("scope", "")),
        )
    except (KeyError, TypeError, ValueError) as exc:
        raise GoogleError("Respuesta de Google inesperada al obtener los tokens.") from exc


def exchange_code(code: str) -> Tokens:
    return _token_request({"grant_type": "authorization_code", "code": code, "redirect_uri": cfg()["REDIRECT_URI"]})


def refresh(refresh_token: str) -> Tokens:
    return _token_request({"grant_type": "refresh_token", "refresh_token": refresh_token})


def revoke(token: str) -> None:
    """Revoca en Google (mejor esfuerzo: los tokens se borran de la base igual)."""
    conf = cfg()
    try:
        requests.post(conf["REVOKE_ENDPOINT"], data={"token": token}, timeout=conf["HTTP_TIMEOUT"])
    except requests.RequestException:
        log.warning("google_revoke_unreachable")


def userinfo(access_token: str) -> dict[str, Any]:
    conf = cfg()
    try:
        response = requests.get(
            conf["USERINFO_ENDPOINT"],
            headers={"Authorization": f"Bearer {access_token}"},
            timeout=conf["HTTP_TIMEOUT"],
        )
    except requests.RequestException as exc:
        raise GoogleError("No se pudo contactar a Google. Inténtalo de nuevo.") from exc
    if response.status_code != 200:
        raise GoogleError("Google no devolvió los datos de la cuenta.", auth=True)
    return _safe_json(response)


# --- Drive API -------------------------------------------------------------------------------------


class Drive:
    """Llamadas a Drive con el access token vigente de una persona (lo renueva services.py)."""

    def __init__(self, access_token: str) -> None:
        self.access_token = access_token
        self.conf = cfg()

    def _send(
        self,
        method: str,
        url: str,
        *,
        params: dict[str, str] | None = None,
        json_body: Any = None,
        data: bytes | None = None,
        content_type: str | None = None,
        stream: bool = False,
    ) -> requests.Response:
        headers = {"Authorization": f"Bearer {self.access_token}"}
        if content_type:
            headers["Content-Type"] = content_type
        try:
            response = requests.request(
                method,
                url,
                params={"supportsAllDrives": "true", **(params or {})},
                json=json_body,
                data=data,
                headers=headers,
                timeout=self.conf["HTTP_TIMEOUT"],
                stream=stream,
            )
        except requests.RequestException as exc:
            raise GoogleError("No se pudo contactar a Google Drive. Inténtalo de nuevo.") from exc
        if response.status_code == 401:
            raise GoogleError("Google no aceptó tu sesión; vuelve a conectar tu cuenta.", auth=True)
        if response.status_code == 404:
            raise GoogleError(
                "El archivo no existe en Drive o tu cuenta no tiene acceso a él desde AUXO. Elígelo con el "
                "selector de Google para darle acceso.",
                code=status.HTTP_404_NOT_FOUND,
            )
        if response.status_code == 403:
            raise GoogleError(
                "Google Drive no permite esta operación con tu cuenta (permiso o cuota).",
                code=status.HTTP_403_FORBIDDEN,
            )
        if response.status_code >= 400:
            log.warning("google_drive_failed", extra={"status": response.status_code})
            raise GoogleError(f"Google Drive respondió con error {response.status_code}.")
        return response

    def get_file(self, file_id: str) -> dict[str, Any]:
        url = f"{self.conf['DRIVE_API']}/files/{quote(file_id, safe='')}"
        return _safe_json(self._send("GET", url, params={"fields": FILE_FIELDS}))

    def export_html(self, file_id: str) -> str:
        """Contenido de un Google Doc como HTML (máximo MAX_EXPORT_BYTES)."""
        url = f"{self.conf['DRIVE_API']}/files/{quote(file_id, safe='')}/export"
        response = self._send("GET", url, params={"mimeType": "text/html"}, stream=True)
        limit = int(self.conf["MAX_EXPORT_BYTES"])
        chunks: list[bytes] = []
        size = 0
        for chunk in response.iter_content(64 * 1024):
            size += len(chunk)
            if size > limit:
                response.close()
                raise GoogleError(
                    "El documento es demasiado grande para importarlo (máximo 2 MB sin imágenes).",
                    code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                )
            chunks.append(chunk)
        return b"".join(chunks).decode(response.encoding or "utf-8", errors="replace")

    def _multipart(self, metadata: dict[str, Any], html: str) -> tuple[bytes, str]:
        boundary = f"auxo-{secrets.token_hex(12)}"
        body = (
            f"--{boundary}\r\nContent-Type: application/json; charset=UTF-8\r\n\r\n{json.dumps(metadata)}\r\n"
            f"--{boundary}\r\nContent-Type: text/html; charset=UTF-8\r\n\r\n{html}\r\n--{boundary}--\r\n"
        )
        return body.encode(), f"multipart/related; boundary={boundary}"

    def create_doc(self, name: str, html: str) -> dict[str, Any]:
        """Crea un Google Doc en «Mi unidad» de la persona a partir de HTML (Google lo convierte)."""
        data, content_type = self._multipart({"name": name, "mimeType": GOOGLE_DOC}, html)
        response = self._send(
            "POST",
            f"{self.conf['UPLOAD_API']}/files",
            params={"uploadType": "multipart", "fields": FILE_FIELDS},
            data=data,
            content_type=content_type,
        )
        return _safe_json(response)

    def update_doc(self, file_id: str, name: str, html: str) -> dict[str, Any]:
        """Reemplaza el contenido (y el nombre) de un Google Doc con el HTML dado."""
        data, content_type = self._multipart({"name": name}, html)
        response = self._send(
            "PATCH",
            f"{self.conf['UPLOAD_API']}/files/{quote(file_id, safe='')}",
            params={"uploadType": "multipart", "fields": FILE_FIELDS},
            data=data,
            content_type=content_type,
        )
        return _safe_json(response)

    def share_with(self, file_id: str, email: str, role: str = "writer") -> None:
        url = f"{self.conf['DRIVE_API']}/files/{quote(file_id, safe='')}/permissions"
        self._send(
            "POST",
            url,
            params={"sendNotificationEmail": "false"},
            json_body={"type": "user", "role": role, "emailAddress": email},
        )
