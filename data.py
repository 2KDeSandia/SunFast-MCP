"""Carga de los datos de prueba (datos.json).

Para usar otros datos basta reemplazar datos.json; el código no cambia.
Los campos internos (proveedor, costos) viven aquí pero NUNCA salen a un
cliente: ver logica.py.
"""

import json
import os

_RUTA = os.path.join(os.path.dirname(os.path.abspath(__file__)), "datos.json")

with open(_RUTA, encoding="utf-8") as f:
    _DATOS = json.load(f)

HOY = _DATOS["hoy"]
MARGEN = _DATOS["margen"]
USUARIOS = {u["email"].strip().lower(): u for u in _DATOS["usuarios"]}
VIAJES = _DATOS["viajes"]
COSTOS_PROVEEDOR = _DATOS["costos_proveedor"]
