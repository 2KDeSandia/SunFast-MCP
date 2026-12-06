"""Pruebas rápidas del candado. Correr con:  python prueba_logica.py"""
import json

from data import USUARIOS
from logica import listar, rastrear

ana = USUARIOS["ana@uno.example"]["empresa"]
beto = USUARIOS["beto@dos.example"]["empresa"]
equipo = USUARIOS["ops@equipo.example"]["empresa"]

# Punto 1: Ana en tránsito -> solo 20418
assert [c["folio"] for c in listar(ana, "En transito")] == ["20418"]
assert {c["folio"] for c in listar(ana)} == {"20418", "20402", "20425", "20390"}
assert {c["folio"] for c in listar(beto)} == {"20431", "20377"}
assert listar(equipo) == []

# Punto 2: la 20431 no es de Ana; folio inexistente se ve igual
assert rastrear(ana, "20431") is None
assert rastrear(ana, "99999") is None
assert rastrear(ana, "20418")["folio"] == "20418"

# Nada interno en ninguna salida de ningún cliente
prohibidos = ["Transportes Alfa", "Fletes Beta", "Carga Gamma", "Línea Delta",
              "costo", "64000", "66000", "58000", "proveedor", "Pago al"]
for empresa in (ana, beto):
    salida = json.dumps(listar(empresa), ensure_ascii=False)
    for c in listar(empresa):
        salida += json.dumps(rastrear(empresa, c["folio"]), ensure_ascii=False)
    for p in prohibidos:
        assert p.lower() not in salida.lower(), f"se filtró: {p}"
print("TODAS LAS PRUEBAS PASARON")

# ---------------------------------------------------------------------------
# Punto 3: cotización
# ---------------------------------------------------------------------------
from logica import calcular_precio, cotizar, costos_aplicables

c = cotizar("Guadalajara", "Ensenada", "Seco")
assert c["precio"] == 75000 and c["mensaje"] == "75,000 MXN por viaje, sin IVA", c
assert cotizar("Guadalajara, Jal.", "Ensenada, B.C.", "seco")["precio"] == 75000
assert cotizar("Hermosillo", "Tijuana", "Refrigerado")["precio"] == 50000
# menos de 3 costos vigentes -> sin precio automático
assert cotizar("Culiacán", "Ensenada", "Seco")["precio_automatico"] is False
assert cotizar("Hermosillo", "Tijuana", "Seco")["precio_automatico"] is False
assert cotizar("Guadalajara", "Ensenada", "Refrigerado")["precio_automatico"] is False
assert cotizar("Tokio", "Ensenada", "Seco")["precio_automatico"] is False
# el margen es parámetro
assert cotizar("Guadalajara", "Ensenada", "Seco", margen=0)["precio"] == 66000
# vencidos y reemplazados no cuentan (Épsilon vencido, Alfa 60000 reemplazado)
usados = sorted(x["costo"] for x in costos_aplicables("Guadalajara", "Ensenada", "Seco"))
assert usados == [64000, 66000, 68000, 90000], usados
# el último día de vigencia todavía vale; al día siguiente Gamma ya no
assert cotizar("Guadalajara", "Ensenada", "Seco", hoy="2026-12-16")["precio"] == 75000
assert cotizar("Guadalajara", "Ensenada", "Seco", hoy="2026-12-17")["precio"] == 83334
# redondeo hacia arriba y margen inválido
assert calcular_precio([{"costo": 100}] * 3, 0.12) == 114  # 113.63 -> 114
try:
    calcular_precio([{"costo": 100}] * 3, 1)
    raise SystemExit("margen 1 debía fallar")
except ValueError:
    pass
# la respuesta nunca trae costos ni proveedores
texto = json.dumps([cotizar("Guadalajara", "Ensenada", "Seco"), cotizar("Culiacán", "Ensenada", "Seco")], ensure_ascii=False).lower()
for p in ("costo", "proveedor", "alfa", "beta", "gamma", "delta", "64000", "66000", "68000", "90000"):
    assert p not in texto, f"se filtró en cotizar: {p}"
print("COTIZACIÓN: PRUEBAS PASARON")

# ---------------------------------------------------------------------------
# Punto 4: pedir camión
# ---------------------------------------------------------------------------
from logica import armar_pedido

p, err = armar_pedido("Hermosillo", "Tijuana", "2026-12-07", "refrigerado", "Uva de mesa")
assert err is None and p["equipo"] == "Refrigerado" and p["fecha"] == "2026-12-07", (p, err)
assert p["ruta"] == "Hermosillo → Tijuana" and p["producto"] == "Uva de mesa"
assert armar_pedido("A", "B", "2026-12-04", "seco")[1]          # fecha pasada
assert armar_pedido("A", "B", "07/12/2026", "seco")[1]          # formato malo
assert armar_pedido("A", "B", "2026-12-07", "plataforma")[1]    # equipo inválido
assert armar_pedido("", "B", "2026-12-07", "seco")[1]           # falta origen
print("PEDIR CAMIÓN: PRUEBAS PASARON")
