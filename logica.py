"""Reglas de negocio, sin nada de MCP/OAuth para poder probarlas solas.

Regla de oro: toda consulta de un cliente pasa por viajes_de_empresa(), que
filtra por empresa, y toda salida pasa por resumen()/detalle()/cotizar(), que
solo devuelven campos permitidos. Así costos y proveedor no pueden salir
aunque los datos cambien.

Cotización (ver calcular_precio):
    precio = promedio(3 costos más bajos) / (1 - margen), redondeado hacia arriba.

Uso por línea de comandos (para probar otro margen):
    python logica.py Guadalajara Ensenada Seco --margen 0.15
"""

import math
import unicodedata
from datetime import date, timedelta
from fractions import Fraction

from data import COSTOS_PROVEEDOR, HOY, MARGEN, VIAJES

CAMPOS_RESUMEN = (
    "folio",
    "estado",
    "origen",
    "destino",
    "equipo",
    "producto",
    "fecha_carga",
    "fecha_entrega",
)
CAMPOS_OPCIONALES = ("unidad", "operador", "gps_url", "factura")
MINIMO_COSTOS = 3


def norm(texto: str) -> str:
    """Minúsculas y sin acentos, para comparar texto."""
    sin = unicodedata.normalize("NFD", str(texto))
    return "".join(c for c in sin if unicodedata.category(c) != "Mn").lower().strip()


# ----------------------------------------------------------------------------
# Cargas del cliente
# ----------------------------------------------------------------------------
def viajes_de_empresa(empresa: str | None) -> list[dict]:
    """ÚNICO punto de acceso a los viajes de un cliente (filtro por empresa)."""
    if not empresa:
        return []
    return [v for v in VIAJES if v["empresa"] == empresa]


def _documento_publico(doc: dict) -> bool:
    nombre = norm(doc.get("nombre", ""))
    # Doble seguro: además de la marca "interno", se descartan por nombre.
    return not doc.get("interno") and "proveedor" not in nombre and not nombre.startswith("pago")


def resumen(viaje: dict) -> dict:
    return {k: viaje.get(k) for k in CAMPOS_RESUMEN}


def detalle(viaje: dict) -> dict:
    salida = resumen(viaje)
    for k in CAMPOS_OPCIONALES:
        if viaje.get(k):
            salida[k] = viaje[k]
    salida["documentos"] = [
        {"nombre": d["nombre"], "url": d["url"]}
        for d in viaje.get("documentos", [])
        if _documento_publico(d)
    ]
    return salida


def listar(empresa: str | None, estado: str | None = None) -> list[dict]:
    viajes = viajes_de_empresa(empresa)
    if estado:
        q = norm(estado)
        viajes = [v for v in viajes if q in norm(v["estado"])]
    return [resumen(v) for v in viajes]


def rastrear(empresa: str | None, folio: str) -> dict | None:
    """Devuelve el detalle, o None si no existe O es de otra empresa
    (las dos situaciones son indistinguibles para quien pregunta)."""
    folio = str(folio).strip().lstrip("#")
    for v in viajes_de_empresa(empresa):
        if v["folio"] == folio:
            return detalle(v)
    return None


# ----------------------------------------------------------------------------
# Cotización
# ----------------------------------------------------------------------------
def _ciudad(texto: str) -> str:
    """'Guadalajara, Jal.' y 'guadalajara' -> 'guadalajara'."""
    return norm(str(texto).split(",")[0])


def _equipo(texto: str) -> str:
    n = norm(texto)
    if "seco" in n or "seca" in n:
        return "seco"
    if "refrig" in n or "reefer" in n:
        return "refrigerado"
    return n


def costos_aplicables(origen: str, destino: str, equipo: str, hoy: str = HOY) -> list[dict]:
    """Costos de proveedor que cuentan para la ruta y el equipo:
    1) solo vigentes (fecha + vigencia_dias no ha pasado), y
    2) de cada proveedor, solo su costo más reciente."""
    hoy_d = date.fromisoformat(hoy)
    o, d, e = _ciudad(origen), _ciudad(destino), _equipo(equipo)
    vigentes = []
    for c in COSTOS_PROVEEDOR:
        if (_ciudad(c["origen"]), _ciudad(c["destino"]), _equipo(c["equipo"])) != (o, d, e):
            continue
        vence = date.fromisoformat(c["fecha"]) + timedelta(days=c["vigencia_dias"])
        if vence >= hoy_d:  # el día que vence todavía vale
            vigentes.append(c)
    mas_reciente: dict[str, dict] = {}
    for c in sorted(vigentes, key=lambda c: c["fecha"]):
        mas_reciente[c["proveedor"]] = c
    return list(mas_reciente.values())


def calcular_precio(costos: list[dict], margen: float) -> int | None:
    """promedio(3 costos más bajos) / (1 - margen), redondeado hacia arriba.
    Con menos de 3 costos no hay precio automático (None).
    Usa fracciones exactas para que 66000 / 0.88 sea 75000 y no 75001."""
    if not 0 <= margen < 1:
        raise ValueError("El margen debe estar entre 0 y 1 (sin incluir 1).")
    if len(costos) < MINIMO_COSTOS:
        return None
    tres_bajos = sorted(c["costo"] for c in costos)[:MINIMO_COSTOS]
    promedio = Fraction(sum(tres_bajos), MINIMO_COSTOS)
    return math.ceil(promedio / (1 - Fraction(str(margen))))


def cotizar(origen: str, destino: str, equipo: str, margen: float = MARGEN, hoy: str = HOY) -> dict:
    """Respuesta para el cliente: solo el precio. Nunca costos ni proveedores."""
    costos = costos_aplicables(origen, destino, equipo, hoy)
    precio = calcular_precio(costos, margen)
    if precio is None:
        return {
            "precio_automatico": False,
            "mensaje": (
                "Esta ruta no tiene precio automático por ahora. "
                "Un asesor de Sunfast puede cotizarla contigo."
            ),
        }
    ref = costos[0]
    return {
        "precio_automatico": True,
        "origen": ref["origen"],
        "destino": ref["destino"],
        "equipo": ref["equipo"],
        "precio": precio,
        "moneda": "MXN",
        "por": "viaje",
        "iva_incluido": False,
        "mensaje": f"{precio:,} MXN por viaje, sin IVA",
    }


# ----------------------------------------------------------------------------
# Pedir camión
# ----------------------------------------------------------------------------
def armar_pedido(origen: str, destino: str, fecha: str, equipo: str, producto: str | None = None, hoy: str = HOY):
    """Valida y normaliza un pedido. Devuelve (pedido, None) o (None, mensaje_de_error)."""
    origen, destino = str(origen).strip(), str(destino).strip()
    if not origen or not destino:
        return None, "Faltan el origen y el destino."
    try:
        f = date.fromisoformat(str(fecha).strip())
    except ValueError:
        return None, "La fecha debe tener el formato AAAA-MM-DD, por ejemplo 2026-12-07."
    if f < date.fromisoformat(hoy):
        return None, "La fecha de carga no puede ser anterior a hoy."
    eq = _equipo(equipo)
    if eq not in ("seco", "refrigerado"):
        return None, "El equipo debe ser 'Seco' o 'Refrigerado'."
    return {
        "ruta": f"{origen} → {destino}",
        "origen": origen,
        "destino": destino,
        "fecha": f.isoformat(),
        "equipo": eq.capitalize(),
        "producto": (str(producto).strip() or None) if producto else None,
    }, None


if __name__ == "__main__":
    import argparse

    ap = argparse.ArgumentParser(description="Cotiza una ruta con el margen que quieras.")
    ap.add_argument("origen")
    ap.add_argument("destino")
    ap.add_argument("equipo")
    ap.add_argument("--margen", type=float, default=MARGEN)
    ap.add_argument("--hoy", default=HOY, help="fecha AAAA-MM-DD")
    a = ap.parse_args()
    print(cotizar(a.origen, a.destino, a.equipo, margen=a.margen, hoy=a.hoy))
