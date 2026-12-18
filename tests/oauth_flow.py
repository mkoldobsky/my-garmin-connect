"""Prueba de punta a punta del servidor remoto: OAuth (DCR + PKCE) y llamadas MCP.

Uso:  uv run python tests/oauth_flow.py https://tu-servidor  (o http://localhost:8000)
Pide la contraseña de dueño por teclado, o la toma de OWNER_PASSWORD.
"""

import base64
import getpass
import hashlib
import json
import os
import secrets
import sys
from urllib.parse import parse_qs, urlparse

import httpx

BASE = (sys.argv[1] if len(sys.argv) > 1 else "http://localhost:8000").rstrip("/")
REDIRECT = "http://localhost:9999/callback"
c = httpx.Client(timeout=60, follow_redirects=False)


def check(cond, msg):
    print(("OK   " if cond else "FAIL ") + msg)
    if not cond:
        sys.exit(1)


# 1. Sin token -> 401 con metadata del recurso
r = c.post(f"{BASE}/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "tools/list"},
           headers={"Accept": "application/json, text/event-stream"})
check(r.status_code == 401 and "resource_metadata" in r.headers.get("www-authenticate", ""),
      f"/mcp sin token devuelve 401 ({r.status_code})")

# 2. Descubrimiento
prm = c.get(f"{BASE}/.well-known/oauth-protected-resource/mcp").json()
asm = c.get(f"{BASE}/.well-known/oauth-authorization-server").json()
check(bool(prm.get("authorization_servers")) and "registration_endpoint" in asm, "metadata OAuth")

# 3. Redirección no permitida -> rechazo
r = c.post(asm["registration_endpoint"], json={"redirect_uris": ["https://evil.example/cb"],
                                               "client_name": "malo"})
check(r.status_code == 400, f"registro con redirect ajeno rechazado ({r.status_code})")

# 4. Registro dinámico
reg = c.post(asm["registration_endpoint"], json={
    "redirect_uris": [REDIRECT], "client_name": "Prueba local",
    "token_endpoint_auth_method": "client_secret_post",
    "grant_types": ["authorization_code", "refresh_token"], "response_types": ["code"]}).json()
check("client_id" in reg, "registro dinámico de cliente")

# 5. Authorize con PKCE -> página de login
verifier = secrets.token_urlsafe(48)
challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
r = c.get(asm["authorization_endpoint"], params={
    "response_type": "code", "client_id": reg["client_id"], "redirect_uri": REDIRECT,
    "code_challenge": challenge, "code_challenge_method": "S256", "state": "xyz",
    "resource": f"{BASE}/mcp"})
check(r.status_code in (302, 307) and "/login?req=" in r.headers["location"], "authorize redirige al login")
req = parse_qs(urlparse(r.headers["location"]).query)["req"][0]

# 6. Contraseña incorrecta
r = c.post(f"{BASE}/login", data={"req": req, "password": "incorrecta"})
check(r.status_code == 401, "contraseña incorrecta rechazada")

# 7. Contraseña correcta -> código
pw = os.getenv("OWNER_PASSWORD") or getpass.getpass("Contraseña de dueño: ")
r = c.post(f"{BASE}/login", data={"req": req, "password": pw})
check(r.status_code == 302 and r.headers["location"].startswith(REDIRECT), "login correcto redirige con código")
q = parse_qs(urlparse(r.headers["location"]).query)
check(q.get("state") == ["xyz"], "state preservado")

# 8. PKCE incorrecto -> rechazo; correcto -> tokens
token_url = asm["token_endpoint"]
base_form = {"grant_type": "authorization_code", "code": q["code"][0], "redirect_uri": REDIRECT,
             "client_id": reg["client_id"], "client_secret": reg.get("client_secret", "")}
r = c.post(token_url, data={**base_form, "code_verifier": "x" * 50})
check(r.status_code == 400, "PKCE incorrecto rechazado")
tok = c.post(token_url, data={**base_form, "code_verifier": verifier}).json()
check("access_token" in tok and "refresh_token" in tok, "intercambio de código por tokens")

# 9. Refresh
tok2 = c.post(token_url, data={"grant_type": "refresh_token", "refresh_token": tok["refresh_token"],
                               "client_id": reg["client_id"], "client_secret": reg.get("client_secret", "")}).json()
check("access_token" in tok2, "refresh token")

# 10. MCP con token
H = {"Authorization": f"Bearer {tok2['access_token']}", "Accept": "application/json, text/event-stream",
     "MCP-Protocol-Version": "2025-06-18"}


def rpc(method, params=None, id_=1):
    r = c.post(f"{BASE}/mcp", headers=H, json={"jsonrpc": "2.0", "id": id_, "method": method,
                                                "params": params or {}})
    return r.status_code, (r.json() if r.content else None)


st, res = rpc("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                             "clientInfo": {"name": "test", "version": "1"}})
check(st == 200 and "result" in res, f"initialize ({st})")
st, res = rpc("tools/list")
names = [t["name"] for t in res["result"]["tools"]]
check(len(names) == 15, f"tools/list: {len(names)} herramientas")
st, res = rpc("tools/call", {"name": "get_daily_summary", "arguments": {}})
text = res["result"]["content"][0]["text"]
check(not res["result"].get("isError"), f"get_daily_summary con datos reales: {text[:120]}")
data = json.loads(text)
print("     fecha:", data.get("calendarDate"), "| pasos:", data.get("totalSteps"))

# 11. Token adulterado
H["Authorization"] = "Bearer " + tok2["access_token"][:-3] + "abc"
st, _ = rpc("tools/list")
check(st == 401, "token adulterado rechazado")
print("\nTodo OK")
