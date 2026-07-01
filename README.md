# Facturas

Herramienta web para **desbloquear facturas en PDF** (archivos protegidos con
owner-password/permisos) y **extraer los datos** de una factura argentina
(AFIP/ARCA):

- Punto de venta
- Número de comprobante
- CAE (y su vencimiento)
- Importe total
- CUIT (emisor + todos los detectados)

Pensada para facturas **digitales** (con capa de texto). Si llega un PDF
escaneado (imagen), lo detecta y avisa.

## Stack

- **Backend:** Python + FastAPI. `pikepdf` (qpdf) desbloquea el PDF, `PyMuPDF`
  extrae el texto y un parser con regex identifica los campos.
- **Frontend:** una sola página estática (`app/static/index.html`), sin build.
- **Auth:** un PIN por variable de entorno (cookie de sesión firmada).
- **Historial:** guarda las últimas `HISTORY_MAX` facturas (PDF + texto extraído
  + campos) en `DATA_DIR/history`, como referencia y para depurar la detección.
  Se puede ver, descargar el PDF y borrar desde la UI.

## Desarrollo local

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env        # editá AUTH_PIN y SESSION_SECRET
export $(grep -v '^#' .env | xargs)   # o cargá el .env como prefieras
uvicorn app.main:app --reload --port 8000
```

Abrí http://localhost:8000

## Docker

```bash
docker build -t facturas .
docker run --rm -p 8000:8000 -e AUTH_PIN=1234 -e SESSION_SECRET=xxx facturas
```

## Despliegue (mariano-server)

Se despliega igual que las otras apps del server, desde `DockerApps/`:

```bash
./deploy.sh ship facturas     # build + push a GHCR + pull/restart en el server
```

Público en **https://facturas.hcgb.com.ar**, reutilizando el túnel de hcgb
(`hcgb-tunnel`): en el dashboard del túnel `hcgb` se agrega el Public Hostname
`facturas.hcgb.com.ar → http://facturas:8000`. Sin puertos publicados en la LAN
ni contenedor de túnel propio.
