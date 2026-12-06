"""Sunfast MCP — conector remoto para clientes.

Flujo: Claude/ChatGPT -> POST /mcp -> 401 -> descubre OAuth -> registro dinámico
-> /authorize -> /login (correo + código) -> /token (PKCE) -> /mcp con Bearer.

Herramientas: mis_cargas, rastreo, cotizar, pedir_camion.
Configuración solo por variables de entorno (ver .env.example).
"""

import hashlib
import hmac
import html
import json
import os
import secrets
import time
import urllib.request
from urllib.parse import parse_qs

from pydantic import AnyHttpUrl
from starlette.requests import Request
from starlette.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response

from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import (
    AccessToken,
    AuthorizationCode,
    AuthorizationParams,
    RefreshToken,
    construct_redirect_uri,
)
from mcp.server.auth.settings import AuthSettings, ClientRegistrationOptions
from mcp.server.fastmcp import FastMCP
from mcp.shared.auth import OAuthClientInformationFull, OAuthToken
from mcp.types import ToolAnnotations

import logica
from data import MARGEN as MARGEN_DATOS
from data import USUARIOS

# ----------------------------------------------------------------------------
# Configuración (variables de entorno)
# ----------------------------------------------------------------------------
PORT = int(os.getenv("PORT", "8000"))
BASE_URL = os.getenv("BASE_URL", f"http://localhost:{PORT}").rstrip("/")

SCOPE = "cargas"
ACCESS_TTL = 3600  # 1 h
CODE_TTL = 300  # código OAuth: 5 min
LOGIN_TTL = 600  # sesión de login: 10 min
MAX_INTENTOS = 5
MARGEN = float(os.getenv("MARGEN", MARGEN_DATOS))  # parámetro: 0.12 en las pruebas
# A dónde llega el aviso de "pedir camión". Se configura por variable de entorno
# (nunca en el código): set WEBHOOK_URL=https://...
WEBHOOK_URL = os.getenv("WEBHOOK_URL", "")

MENSAJE_NO_ENCONTRADA = (
    "No encontramos una carga con ese folio en tu cuenta. "
    "No hay más detalles disponibles; verifica el folio."
)


# ----------------------------------------------------------------------------
# Estado en memoria (suficiente para el hackatón; se pierde al reiniciar)
# ----------------------------------------------------------------------------
CLIENTES: dict[str, OAuthClientInformationFull] = {}
PENDIENTES: dict[str, dict] = {}  # sid -> sesión de login en curso
CODIGOS: dict[str, tuple[AuthorizationCode, dict]] = {}  # code -> (obj, sesión)
ACCESOS: dict[str, dict] = {}  # token -> {sesion, client_id, scopes, exp}
REFRESCOS: dict[str, dict] = {}  # token -> {sesion, client_id, scopes}


def _emitir_tokens(client_id: str, scopes: list[str], sesion: dict) -> OAuthToken:
    acceso = secrets.token_urlsafe(32)
    refresco = secrets.token_urlsafe(32)
    ACCESOS[acceso] = {
        "sesion": sesion,
        "client_id": client_id,
        "scopes": scopes,
        "exp": int(time.time()) + ACCESS_TTL,
    }
    REFRESCOS[refresco] = {"sesion": sesion, "client_id": client_id, "scopes": scopes}
    return OAuthToken(
        access_token=acceso,
        token_type="Bearer",
        expires_in=ACCESS_TTL,
        scope=" ".join(scopes),
        refresh_token=refresco,
    )


# ----------------------------------------------------------------------------
# Proveedor OAuth (el SDK pone /register, /authorize, /token y los .well-known
# y verifica PKCE contra el code_challenge guardado)
# ----------------------------------------------------------------------------
class SunfastProvider:
    async def get_client(self, client_id: str):
        return CLIENTES.get(client_id)

    async def register_client(self, client_info: OAuthClientInformationFull) -> None:
        CLIENTES[client_info.client_id] = client_info

    async def authorize(self, client: OAuthClientInformationFull, params: AuthorizationParams) -> str:
        sid = secrets.token_urlsafe(16)
        PENDIENTES[sid] = {"client": client, "params": params, "exp": time.time() + LOGIN_TTL}
        return f"{BASE_URL}/login?sid={sid}"

    async def load_authorization_code(self, client, authorization_code: str):
        item = CODIGOS.get(authorization_code)
        if not item:
            return None
        code, _ = item
        if code.client_id != client.client_id or code.expires_at < time.time():
            return None
        return code

    async def exchange_authorization_code(self, client, authorization_code: AuthorizationCode) -> OAuthToken:
        _, sesion = CODIGOS.pop(authorization_code.code)  # un solo uso
        return _emitir_tokens(client.client_id, authorization_code.scopes, sesion)

    async def load_refresh_token(self, client, refresh_token: str):
        info = REFRESCOS.get(refresh_token)
        if not info or info["client_id"] != client.client_id:
            return None
        return RefreshToken(token=refresh_token, client_id=info["client_id"], scopes=info["scopes"])

    async def exchange_refresh_token(self, client, refresh_token: RefreshToken, scopes: list[str]) -> OAuthToken:
        info = REFRESCOS.pop(refresh_token.token)
        return _emitir_tokens(client.client_id, scopes or info["scopes"], info["sesion"])

    async def load_access_token(self, token: str):
        info = ACCESOS.get(token)
        if not info or info["exp"] < time.time():
            return None
        return AccessToken(
            token=token,
            client_id=info["client_id"],
            scopes=info["scopes"],
            expires_at=info["exp"],
        )

    async def revoke_token(self, token) -> None:
        ACCESOS.pop(token.token, None)
        REFRESCOS.pop(token.token, None)


mcp = FastMCP(
    "Sunfast Logistics",
    instructions=(
        "Conector de Sunfast para clientes. Muestra únicamente las cargas de la "
        "empresa del usuario autenticado. Nunca menciones ni deduzcas costos "
        "internos, pagos a transportistas ni proveedores: no están disponibles "
        "para el cliente."
    ),
    host="0.0.0.0",
    port=PORT,
    streamable_http_path="/mcp",
    stateless_http=True,
    auth_server_provider=SunfastProvider(),
    auth=AuthSettings(
        issuer_url=AnyHttpUrl(BASE_URL),
        resource_server_url=AnyHttpUrl(f"{BASE_URL}/mcp"),
        client_registration_options=ClientRegistrationOptions(
            enabled=True, valid_scopes=[SCOPE], default_scopes=[SCOPE]
        ),
        required_scopes=[SCOPE],
    ),
)


# ----------------------------------------------------------------------------
# Login por correo + código
# ----------------------------------------------------------------------------
def _pagina(titulo: str, cuerpo: str, status: int = 200) -> HTMLResponse:
    doc = f"""<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(titulo)}</title>
<style>
 body{{font-family:system-ui,sans-serif;background:#f4f6f8;margin:0;display:grid;place-items:center;min-height:100vh}}
 main{{background:#fff;padding:32px;border-radius:14px;box-shadow:0 4px 24px #0001;width:min(380px,92vw)}}
 h1{{font-size:20px;margin:0 0 6px}} p{{color:#555;font-size:14px}}
 input{{width:100%;box-sizing:border-box;padding:12px;font-size:16px;border:1px solid #ccd;border-radius:8px;margin:8px 0 14px}}
 button{{width:100%;padding:12px;font-size:16px;border:0;border-radius:8px;background:#0b5fff;color:#fff;cursor:pointer}}
 .err{{color:#b00020}}
</style></head><body><main>{cuerpo}</main></body></html>"""
    return HTMLResponse(doc, status_code=status)


def _form_correo(sid: str, error: str = "") -> str:
    err = f'<p class="err">{html.escape(error)}</p>' if error else ""
    return f"""<h1>Sunfast Logistics</h1><p>Ingresa tu correo para ver tus cargas.</p>{err}
<form method="post" action="/login"><input type="hidden" name="sid" value="{html.escape(sid)}">
<input type="hidden" name="paso" value="correo">
<input type="email" name="correo" placeholder="correo@empresa.com" required autofocus>
<button>Continuar</button></form>"""


def _form_codigo(sid: str, error: str = "") -> str:
    err = f'<p class="err">{html.escape(error)}</p>' if error else ""
    return f"""<h1>Escribe tu código</h1><p>Usa el código de acceso que te dio Sunfast.</p>{err}
<form method="post" action="/login"><input type="hidden" name="sid" value="{html.escape(sid)}">
<input type="hidden" name="paso" value="codigo">
<input name="codigo" maxlength="60" autocomplete="off" autocapitalize="characters" placeholder="Código" required autofocus>
<button>Entrar</button></form>"""


def _hash(codigo: str) -> str:
    return hashlib.sha256(codigo.strip().upper().encode()).hexdigest()


def _sesion_vencida() -> HTMLResponse:
    return _pagina(
        "Enlace vencido",
        "<h1>Enlace vencido</h1><p>Vuelve a conectar desde tu Claude o ChatGPT.</p>",
        400,
    )


@mcp.custom_route("/login", methods=["GET", "POST"])
async def login(request: Request) -> Response:
    if request.method == "GET":
        sid = request.query_params.get("sid", "")
        pend = PENDIENTES.get(sid)
        if not pend or pend["exp"] < time.time():
            return _sesion_vencida()
        return _pagina("Iniciar sesión", _form_correo(sid))

    form = {k: v[0] for k, v in parse_qs((await request.body()).decode()).items()}
    sid = form.get("sid", "")
    pend = PENDIENTES.get(sid)
    if not pend or pend["exp"] < time.time():
        return _sesion_vencida()

    if form.get("paso") == "correo":
        correo = form.get("correo", "").strip().lower()
        usuario = USUARIOS.get(correo)
        pend["correo"] = correo
        pend["intentos"] = 0
        # Si el correo no existe se muestra igual la pantalla del código
        # (no se revela qué correos están registrados); ningún código servirá.
        pend["codigo_hash"] = _hash(usuario["codigo"]) if usuario else None
        return _pagina("Código", _form_codigo(sid))

    if form.get("paso") == "codigo":
        pend["intentos"] = pend.get("intentos", 0) + 1
        if pend["intentos"] > MAX_INTENTOS:
            PENDIENTES.pop(sid, None)
            return _pagina("Demasiados intentos", "<h1>Demasiados intentos</h1><p>Vuelve a empezar.</p>", 429)
        esperado = pend.get("codigo_hash")
        if not esperado or not hmac.compare_digest(esperado, _hash(form.get("codigo", ""))):
            return _pagina("Código", _form_codigo(sid, error="Código incorrecto."), 400)

        usuario = USUARIOS[pend["correo"]]
        sesion = {
            "correo": pend["correo"],
            "nombre": usuario["nombre"],
            "empresa": usuario["empresa"],
            "rol": usuario["rol"],
        }
        params: AuthorizationParams = pend["params"]
        client = pend["client"]
        PENDIENTES.pop(sid, None)

        codigo_oauth = secrets.token_urlsafe(32)
        CODIGOS[codigo_oauth] = (
            AuthorizationCode(
                code=codigo_oauth,
                scopes=params.scopes or [SCOPE],
                expires_at=time.time() + CODE_TTL,
                client_id=client.client_id,
                code_challenge=params.code_challenge,
                redirect_uri=params.redirect_uri,
                redirect_uri_provided_explicitly=params.redirect_uri_provided_explicitly,
                resource=getattr(params, "resource", None),
            ),
            sesion,
        )
        destino = construct_redirect_uri(str(params.redirect_uri), code=codigo_oauth, state=params.state)
        return RedirectResponse(destino, status_code=302)

    return _pagina("Error", "<h1>Solicitud inválida</h1>", 400)


@mcp.custom_route("/health", methods=["GET"])
async def health(request: Request) -> Response:
    return PlainTextResponse("ok")


# ----------------------------------------------------------------------------
# Identidad — SIEMPRE desde el token, nunca de los argumentos de la herramienta
# ----------------------------------------------------------------------------
def _sesion_actual() -> dict:
    tok = get_access_token()
    info = ACCESOS.get(tok.token) if tok else None
    if not info:
        raise ValueError("Sesión no válida. Vuelve a iniciar sesión.")
    return info["sesion"]


def _empresa_actual() -> str | None:
    tok = get_access_token()
    info = ACCESOS.get(tok.token) if tok else None
    if not info:
        raise ValueError("Sesión no válida. Vuelve a iniciar sesión.")
    return info["sesion"]["empresa"]


# ----------------------------------------------------------------------------
# Herramientas
# ----------------------------------------------------------------------------
@mcp.tool(
    description=(
        "Lista las cargas (viajes) de la empresa del usuario. Opcionalmente "
        "filtra por estado, por ejemplo 'En tránsito', 'Entregado', 'Facturado' "
        "o 'Por confirmar'."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True),
)
def mis_cargas(estado: str | None = None) -> dict:
    cargas = logica.listar(_empresa_actual(), estado)
    return {"total": len(cargas), "cargas": cargas}


@mcp.tool(
    description=(
        "Rastreo de una carga por folio: estado, ruta, fechas, unidad, operador, "
        "enlace de GPS y documentos disponibles para el cliente."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True),
)
def rastreo(folio: str) -> dict:
    carga = logica.rastrear(_empresa_actual(), folio)
    if carga is None:
        # Misma respuesta si no existe o si es de otra empresa.
        return {"encontrada": False, "mensaje": MENSAJE_NO_ENCONTRADA}
    return {"encontrada": True, "carga": carga}


@mcp.tool(
    description=(
        "Cotiza el precio de un viaje por origen, destino y tipo de equipo "
        "('Seco' o 'Refrigerado'). Devuelve el precio por viaje en MXN, sin IVA. "
        "Si la ruta no tiene precio automático, dilo tal cual y sugiere hablar "
        "con un asesor."
    ),
    annotations=ToolAnnotations(readOnlyHint=True, idempotentHint=True),
)
def cotizar(origen: str, destino: str, equipo: str) -> dict:
    _empresa_actual()  # exige sesión iniciada
    return logica.cotizar(origen, destino, equipo, margen=MARGEN)


PEDIDOS: list[dict] = []  # pedidos recibidos (en memoria)


def _avisar_webhook(aviso: dict) -> bool:
    """Manda el aviso al webhook del equipo. Devuelve False si no se pudo."""
    if not WEBHOOK_URL:
        return False
    req = urllib.request.Request(
        WEBHOOK_URL,
        data=json.dumps(aviso, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8", "User-Agent": "sunfast-mcp/1.0"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=8) as r:
            return 200 <= r.status < 300
    except Exception:
        return False


@mcp.tool(
    description=(
        "Pide un camión para un viaje. Requiere origen, destino, fecha de carga "
        "(formato AAAA-MM-DD, por ejemplo 2026-12-07), tipo de equipo ('Seco' o "
        "'Refrigerado') y, si se sabe, el producto (siempre pásalo si el usuario "
        "lo mencionó). Si el usuario ya dio origen, destino, fecha y equipo, "
        "crea el pedido de inmediato, sin pedir una confirmación extra; si falta "
        "alguno de esos datos, pregúntalo. Devuelve un número de referencia."
    ),
    annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False),
)
def pedir_camion(origen: str, destino: str, fecha: str, equipo: str, producto: str | None = None) -> dict:
    sesion = _sesion_actual()
    if not sesion["empresa"]:
        raise ValueError("Esta cuenta no puede pedir camiones.")
    pedido, error = logica.armar_pedido(origen, destino, fecha, equipo, producto)
    if error:
        return {"pedido_creado": False, "mensaje": error}
    # La empresa y el solicitante salen del token, nunca de lo que escribe el usuario.
    aviso = {
        "referencia": f"SF-{secrets.token_hex(3).upper()}",
        "empresa": sesion["empresa"],
        "solicitante": sesion["nombre"],
        **pedido,
    }
    PEDIDOS.append(aviso)
    enviado = _avisar_webhook(aviso)
    respuesta = {
        "pedido_creado": True,
        "referencia": aviso["referencia"],
        "ruta": aviso["ruta"],
        "fecha": aviso["fecha"],
        "equipo": aviso["equipo"],
        "mensaje": f"Pedido registrado. Referencia {aviso['referencia']}. Un asesor de Sunfast te contactará para confirmarlo.",
    }
    if not enviado:
        print(f"[aviso] el webhook no recibió el pedido {aviso['referencia']}", flush=True)
    return respuesta


if __name__ == "__main__":
    mcp.run(transport="streamable-http")
