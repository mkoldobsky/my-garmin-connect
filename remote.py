"""Servidor MCP remoto para Garmin Connect (pensado para Vercel).

- Mismas herramientas que server.py, por Streamable HTTP en /mcp.
- OAuth 2.1 de un solo usuario (vos): Claude se registra solo (DCR) y, al conectar,
  te pide la contraseña de dueño (OWNER_PASSWORD) en /login. No es tu contraseña de Garmin.
- Los tokens de acceso son firmados con OAUTH_SECRET y no se guardan: para revocar todo,
  cambiá OAUTH_SECRET y volvé a desplegar.
- Los tokens de Garmin y los clientes OAuth registrados viven en Vercel Blob (privado).
  Sin BLOB_READ_WRITE_TOKEN (desarrollo local) usa ~/.garminconnect y la carpeta .localstore/.

Variables de entorno:
  OAUTH_SECRET     (obligatoria) secreto aleatorio para firmar tokens
  OWNER_PASSWORD   (obligatoria) contraseña para autorizar a Claude
  PUBLIC_URL       (opcional) URL pública; por defecto https://$VERCEL_PROJECT_PRODUCTION_URL
  GARMIN_TZ        (opcional) zona horaria para "hoy", ej. America/Argentina/Buenos_Aires
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import html
import json
import os
import time
from pathlib import Path
from urllib.parse import urlencode, urlparse

import anyio
from pydantic import AnyUrl
from starlette.requests import Request
from starlette.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response

from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    RefreshToken,
    RegistrationError,
    construct_redirect_uri,
)
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions, RevocationOptions
from mcp.server.mcpserver import MCPServer
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken

import server as garmin

# ---------- Configuración ----------

if os.getenv("PUBLIC_URL"):
    BASE_URL = os.environ["PUBLIC_URL"].rstrip("/")
elif os.getenv("VERCEL_PROJECT_PRODUCTION_URL"):
    BASE_URL = f"https://{os.environ['VERCEL_PROJECT_PRODUCTION_URL']}"
else:
    BASE_URL = "http://localhost:8000"

MCP_URL = f"{BASE_URL}/mcp"
ACCESS_TTL = 60 * 60            # 1 h
REFRESH_TTL = 30 * 24 * 60 * 60  # 30 días
CODE_TTL = 5 * 60
LOGIN_TTL = 10 * 60
TOKENS_PATH = "garmin/tokens.json"

# Solo se aceptan redirecciones a Claude (y localhost para pruebas).
ALLOWED_REDIRECT_HOSTS = {"claude.ai", "claude.com", "localhost", "127.0.0.1"} | {
    h.strip() for h in os.getenv("EXTRA_REDIRECT_HOSTS", "").split(",") if h.strip()
}


def _secret(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"Falta la variable de entorno {name}")
    return value


# ---------- Almacenamiento (Vercel Blob privado, o archivos en local) ----------

USE_BLOB = bool(os.getenv("BLOB_READ_WRITE_TOKEN"))
LOCAL_STORE = Path(__file__).parent / ".localstore"
if os.getenv("VERCEL") and not USE_BLOB:
    raise RuntimeError("Falta BLOB_READ_WRITE_TOKEN: conectá un Blob store privado al proyecto y redesplegá.")

if USE_BLOB:
    from vercel.blob import BlobNotFoundError
    from vercel.blob import sync as blob


def store_get(path: str) -> bytes | None:
    if USE_BLOB:
        try:
            return blob.get_blob(path, access="private").body
        except BlobNotFoundError:
            return None
    f = LOCAL_STORE / path
    return f.read_bytes() if f.exists() else None


def store_put(path: str, data: bytes) -> None:
    if USE_BLOB:
        blob.put_blob(path, data, access="private", allow_overwrite=True,
                      content_type="application/json", cache_control_max_age=60)
        return
    f = LOCAL_STORE / path
    f.parent.mkdir(parents=True, exist_ok=True)
    f.write_bytes(data)


if USE_BLOB:
    garmin.set_token_backend(
        load=lambda: (store_get(TOKENS_PATH) or b"").decode() or None,
        save=lambda tokens: store_put(TOKENS_PATH, tokens.encode()),
    )
# En local, server.py sigue usando ~/.garminconnect.


# ---------- Tokens firmados (sin estado) ----------

def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def _unb64(data: str) -> bytes:
    return base64.urlsafe_b64decode(data + "=" * (-len(data) % 4))


def seal(typ: str, payload: dict, ttl: int) -> str:
    body = _b64(json.dumps({**payload, "typ": typ, "exp": int(time.time()) + ttl},
                           separators=(",", ":")).encode())
    sig = _b64(hmac.new(_secret("OAUTH_SECRET").encode(), body.encode(), hashlib.sha256).digest())
    return f"{body}.{sig}"


def unseal(token: str, typ: str) -> dict | None:
    try:
        body, sig = token.split(".")
        expected = _b64(hmac.new(_secret("OAUTH_SECRET").encode(), body.encode(), hashlib.sha256).digest())
        if not hmac.compare_digest(sig, expected):
            return None
        data = json.loads(_unb64(body))
    except Exception:
        return None
    if data.get("typ") != typ or data.get("exp", 0) < time.time():
        return None
    return data


# ---------- Proveedor OAuth ----------

class OwnerOAuthProvider:
    """Servidor de autorización mínimo para un único dueño."""

    def __init__(self) -> None:
        self._clients: dict[str, OAuthClientInformationFull] = {}

    async def get_client(self, client_id: str) -> OAuthClientInformationFull | None:
        if client_id in self._clients:
            return self._clients[client_id]
        raw = await anyio.to_thread.run_sync(store_get, f"oauth/clients/{client_id}.json")
        if raw is None:
            return None
        info = OAuthClientInformationFull.model_validate_json(raw)
        self._clients[client_id] = info
        return info

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        for uri in client_info.redirect_uris or []:
            host = urlparse(str(uri)).hostname or ""
            if host not in ALLOWED_REDIRECT_HOSTS:
                raise RegistrationError(error="invalid_redirect_uri",
                                        error_description=f"Redirección no permitida: {host}")
        await anyio.to_thread.run_sync(
            store_put, f"oauth/clients/{client_info.client_id}.json",
            client_info.model_dump_json().encode())
        self._clients[client_info.client_id] = client_info

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        req = seal("login", {
            "cid": client.client_id,
            "cname": client.client_name or "",
            "ru": str(params.redirect_uri),
            "rue": params.redirect_uri_provided_explicitly,
            "cc": params.code_challenge,
            "st": params.state,
            "sc": params.scopes or [],
            "res": params.resource,
        }, LOGIN_TTL)
        return f"{BASE_URL}/login?{urlencode({'req': req})}"

    async def load_authorization_code(self, client, authorization_code: str) -> AuthorizationCode | None:
        p = unseal(authorization_code, "code")
        if not p or p["cid"] != client.client_id:
            return None
        return AuthorizationCode(
            code=authorization_code, scopes=p["sc"], expires_at=p["exp"], client_id=p["cid"],
            code_challenge=p["cc"], redirect_uri=AnyUrl(p["ru"]),
            redirect_uri_provided_explicitly=p["rue"], resource=p["res"], subject="owner")

    def _issue(self, client_id: str, scopes: list[str], resource: str | None) -> OAuthToken:
        claims = {"cid": client_id, "sc": scopes, "res": resource}
        return OAuthToken(
            access_token=seal("access", claims, ACCESS_TTL),
            token_type="Bearer",
            expires_in=ACCESS_TTL,
            scope=" ".join(scopes) or None,
            refresh_token=seal("refresh", claims, REFRESH_TTL),
        )

    async def exchange_authorization_code(self, client, authorization_code: AuthorizationCode) -> OAuthToken:
        return self._issue(client.client_id, authorization_code.scopes, authorization_code.resource)

    async def load_refresh_token(self, client, refresh_token: str) -> RefreshToken | None:
        p = unseal(refresh_token, "refresh")
        if not p or p["cid"] != client.client_id:
            return None
        return RefreshToken(token=refresh_token, client_id=p["cid"], scopes=p["sc"],
                            expires_at=p["exp"], resource=p["res"], subject="owner")

    async def exchange_refresh_token(self, client, refresh_token: RefreshToken, scopes: list[str]) -> OAuthToken:
        return self._issue(client.client_id, scopes or refresh_token.scopes, refresh_token.resource)

    async def load_access_token(self, token: str) -> AccessToken | None:
        p = unseal(token, "access")
        if not p:
            return None
        return AccessToken(token=token, client_id=p["cid"], scopes=p["sc"], expires_at=p["exp"],
                           resource=p["res"], subject="owner")

    async def revoke_token(self, token) -> None:
        # Sin estado: para revocar todo, rotar OAUTH_SECRET.
        return None


# ---------- Página de autorización ----------

PAGE = """<!doctype html>
<html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Autorizar acceso · Mi servidor MCP de Garmin</title>
<style>
  body {{ font-family: -apple-system, system-ui, sans-serif; background: #f5f5f4; color: #1c1917;
         display: flex; min-height: 100vh; align-items: center; justify-content: center; margin: 0; }}
  main {{ background: #fff; padding: 2rem; border-radius: 14px; max-width: 380px; width: 90%;
         box-shadow: 0 1px 3px rgba(0,0,0,.08); }}
  h1 {{ font-size: 1.2rem; margin: 0 0 .5rem; }}
  p {{ color: #57534e; font-size: .95rem; line-height: 1.4; }}
  input, button {{ width: 100%; box-sizing: border-box; font-size: 1rem; padding: .7rem; border-radius: 8px; }}
  input {{ border: 1px solid #d6d3d1; margin: .5rem 0 1rem; }}
  button {{ background: #1c1917; color: #fff; border: 0; cursor: pointer; }}
  .err {{ color: #b91c1c; }}
  small {{ color: #78716c; }}
</style></head>
<body><main>
  <h1>Autorizar acceso a tu servidor MCP</h1>
  <p><b>{client}</b> quiere leer tus datos de Garmin a través de tu servidor personal.</p>
  {error}
  <form method="post" action="/login">
    <input type="hidden" name="req" value="{req}">
    <label for="pw">Contraseña de dueño del servidor</label>
    <input id="pw" name="password" type="password" autocomplete="current-password" required autofocus>
    <button type="submit">Autorizar</button>
  </form>
  <p><small>Es la contraseña que definiste al configurar el servidor (OWNER_PASSWORD), no la de tu cuenta de Garmin.</small></p>
</main></body></html>"""


def _page(req: str, client: str, error: str = "", status: int = 200) -> HTMLResponse:
    return HTMLResponse(PAGE.format(
        req=html.escape(req, quote=True), client=html.escape(client or "Una aplicación"),
        error=f'<p class="err">{html.escape(error)}</p>' if error else ""), status_code=status)


def _password_ok(given: str) -> bool:
    expected = _secret("OWNER_PASSWORD")
    return hmac.compare_digest(hashlib.sha256(given.encode()).digest(),
                               hashlib.sha256(expected.encode()).digest())


async def login(request: Request) -> Response:
    if request.method == "GET":
        req = request.query_params.get("req", "")
        p = unseal(req, "login")
        if not p:
            return PlainTextResponse("Solicitud vencida o inválida. Volvé a conectar desde Claude.", 400)
        return _page(req, p.get("cname", ""))

    form = await request.form()
    req = str(form.get("req", ""))
    p = unseal(req, "login")
    if not p:
        return PlainTextResponse("Solicitud vencida o inválida. Volvé a conectar desde Claude.", 400)
    if not _password_ok(str(form.get("password", ""))):
        await anyio.sleep(2)  # frena intentos de fuerza bruta
        return _page(req, p.get("cname", ""), "Contraseña incorrecta.", 401)

    code = seal("code", {k: p[k] for k in ("cid", "ru", "rue", "cc", "sc", "res")}, CODE_TTL)
    return RedirectResponse(construct_redirect_uri(p["ru"], code=code, state=p.get("st")), 302)


async def home(request: Request) -> Response:
    return PlainTextResponse(f"Servidor MCP de Garmin. Endpoint MCP: {MCP_URL}\n")


# ---------- App ----------

mcp = MCPServer(
    "garmin",
    instructions="Datos personales de Garmin Connect (sueño, HRV, actividades, entrenamientos "
                 "planificados desde TrainingPeaks). Solo lectura.",
    auth_server_provider=OwnerOAuthProvider(),
    auth=AuthSettings(
        issuer_url=BASE_URL,
        resource_server_url=MCP_URL,
        client_registration_options=ClientRegistrationOptions(enabled=True),
        revocation_options=RevocationOptions(enabled=False),
        validate_token_resource=False,
    ),
)
for fn in garmin.TOOLS:
    mcp.add_tool(fn)
mcp.custom_route("/login", methods=["GET", "POST"])(login)
mcp.custom_route("/", methods=["GET"])(home)

app = mcp.streamable_http_app(
    stateless_http=True,
    json_response=True,
    # La protección contra DNS rebinding es para servidores en localhost; acá protege OAuth.
    transport_security=TransportSecuritySettings(enable_dns_rebinding_protection=False),
)
