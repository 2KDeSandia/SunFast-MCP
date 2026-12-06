# Sunfast MCP

Conector MCP remoto para que un cliente de Sunfast, desde Claude o ChatGPT, vea
sus cargas, las rastree, cotice y pida un camión.

## Cómo correrlo

```
python -m venv .venv
.venv\Scripts\activate          # Mac/Linux: source .venv/bin/activate
pip install -r requirements.txt
set BASE_URL=https://tu-url-publica   # Mac/Linux: export BASE_URL=...
python server.py
```

El servidor queda en el puerto `8000` y el MCP en `BASE_URL/mcp`.
`BASE_URL` debe ser la URL pública (https) donde se ve el servidor.

## Variables de entorno

| Variable   | Para qué sirve                                   | Por defecto              |
|------------|--------------------------------------------------|--------------------------|
| `BASE_URL` | URL pública del servidor (sin `/` al final)      | `http://localhost:8000`  |
| `PORT`     | Puerto local                                     | `8000`                   |
| `MARGEN`   | Margen de la cotización (ej. `0.15`)             | el de `datos.json` (0.12)|
| `WEBHOOK_URL` | A dónde llega el aviso de "pedir camión"     | (vacío: no se envía)     |

No hay llaves ni tokens en el código ni en el repositorio.

## Inicio de sesión

OAuth 2.1 con PKCE (S256) y registro dinámico de clientes. La pantalla de
`/login` pide correo y código; usuarios y códigos vienen de `datos.json`.

## Herramientas

- `mis_cargas(estado?)`: las cargas de la empresa del usuario.
- `rastreo(folio)`: detalle de una carga propia (unidad, operador, GPS, documentos del cliente).
- `cotizar(origen, destino, equipo)`: precio por viaje en MXN, sin IVA.
- `pedir_camion(origen, destino, fecha, equipo, producto?)`: registra el pedido, devuelve una referencia (`SF-XXXXXX`) y manda un POST JSON a `WEBHOOK_URL` con empresa, solicitante, ruta, fecha, equipo y producto. La empresa sale del token.

## Seguridad

- La empresa sale **siempre del token**, nunca de lo que escribe el usuario
  (`_empresa_actual()` en `server.py`).
- Todo acceso a cargas pasa por `viajes_de_empresa()` en `logica.py`.
- Las salidas son listas blancas de campos: costos, proveedores y documentos
  internos no pueden salir. Un folio ajeno responde igual que uno inexistente.

## Cotización y margen

```
precio = promedio(3 costos más bajos) / (1 - margen)   # redondeado hacia arriba
```

- Solo costos vigentes: `fecha + vigencia_dias` no ha pasado (el último día vale).
- De cada proveedor cuenta su costo más reciente; ruta y equipo deben coincidir.
- Con menos de 3 costos no hay precio automático.
- El margen es un parámetro: `cotizar(..., margen=0.12)` en `logica.py`.

Probar otro margen sin levantar el servidor:

```
python logica.py Guadalajara Ensenada Seco --margen 0.15
```

O arrancar el servidor con otro margen: `set MARGEN=0.15` y `python server.py`.

## Pruebas

```
python prueba_logica.py
```

Comprueba el filtro por empresa, que no salgan costos ni proveedores y los
casos de la cotización (por ejemplo Guadalajara → Ensenada, Seco = 75,000 MXN).

## Archivos

- `server.py`: servidor MCP, OAuth y login.
- `logica.py`: reglas de negocio (cargas, candado, cotización).
- `data.py` + `datos.json`: datos de prueba.
- `prueba_logica.py`: pruebas.
