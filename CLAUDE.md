# CLAUDE.md

Guía para Claude Code al trabajar en este repo.

## Qué es

Herramienta web (español rioplatense) para **desbloquear facturas PDF** y
**extraer sus datos** (facturas argentinas AFIP/ARCA): punto de venta, número de
comprobante, CAE, importe total y CUIT. Vive fuera del repo de Historias
Clínicas; se hostea en el mismo server (`mariano-server`) y sale por
`facturas.hcgb.com.ar` vía Cloudflare Tunnel.

## Arquitectura

- **Backend:** Python + FastAPI (`app/main.py`). Sin base de datos: cada PDF se
  procesa en memoria y se descarta.
- **Lógica de PDF:** `app/parser.py`
  - `unlock_pdf` — `pikepdf` (qpdf) abre el PDF y lo guarda sin cifrado, quitando
    owner-password/restricciones. Si pide contraseña de usuario → `PdfLockedError`.
  - `extract_text` — `PyMuPDF` (fitz) extrae el texto del PDF ya desbloqueado.
  - `parse_factura` — regex tolerantes identifican los campos. Best-effort: si no
    encuentra alguno, lo marca en `warnings` y devuelve igual el texto crudo para
    verificar. Diseñado para facturas **digitales** (con texto), no escaneadas.
- **Frontend:** una sola página estática (`app/static/index.html`), vanilla JS,
  sin build. Login con PIN → subir PDF → tabla de campos + texto extraído.
- **Auth:** `AUTH_PIN` por env; cookie de sesión firmada con `SESSION_SECRET`
  (Starlette SessionMiddleware). Si `AUTH_PIN` está vacío, la app queda abierta.
- **Feedback:** mismo patrón de directorios que el historial, en
  `DATA_DIR/feedback/<id>/feedback.json`. Endpoints `POST/GET /api/feedback`,
  `POST /api/feedback/{id}/comentarios` (comentario y/o cambio de estado en una
  sola llamada) y `DELETE`. Ciclo `nuevo → revision → finalizado`, igual que en
  Historias Clínicas, pero acá hay un solo PIN: no hay dos roles, quien entra
  puede mover cualquier estado. Cada alta/comentario dispara una push al celular
  vía `app/notify.py` (webhook local de Home Assistant, `HA_WEBHOOK_URL`,
  fire-and-forget en un hilo: si HA está caído la app responde igual).
- **API del vigilante** (`app/vigilante.py`, contrato v1 en
  `Proyectos/scripts/feedback-vigilante/CONTRATO.md`, `app` = `facturas`):
  `/api/vigilante/feedback[/{id}[/adjuntos/{ref}|/comentarios]]` con
  `Authorization: Bearer $FEEDBACK_VIGILANTE_TOKEN`, fuera del login por PIN.
  Sin la variable (o con menos de 32 caracteres) dan 404. Comenta como admin
  "Mariano" con `via_vigilante: true` en el `feedback.json` y sin push a HA.
  No hay adjuntos en el feedback de Facturas: `attachments` siempre `[]`.
- **Historial:** guarda las últimas `HISTORY_MAX` (30) facturas en
  `DATA_DIR/history/<id>/` (`factura.pdf` + `meta.json` con campos y `texto`).
  Endpoints `GET/DELETE /api/history[/{id}][/pdf]`. En producción `DATA_DIR=/data`
  es un volumen (`facturas-data`). Sirve de referencia para afinar las regex del
  parser contra facturas reales (leer `meta.json` vía SSH `docker exec`).

## Comandos

```bash
uvicorn app.main:app --reload --port 8000   # dev
docker build -t facturas .                  # imagen
```

Tests (pytest, por ahora solo la API del vigilante):

```bash
pip install -r requirements.txt -r requirements-dev.txt
python -m pytest -v tests
```

## Despliegue

Igual que las otras apps del server, desde `../DockerApps`:

```bash
./deploy.sh ship facturas   # build linux/amd64 + push GHCR + pull/restart en el server
```

- Imagen: `ghcr.io/nanofives/facturas:latest`.
- En `DockerApps/docker-compose.yml` vive el servicio `facturas` (sin puertos
  publicados). NO tiene túnel propio: reutiliza `hcgb-tunnel` agregando el Public
  Hostname `facturas.hcgb.com.ar → http://facturas:8000` en el túnel `hcgb`.
  Secrets en `DockerApps/.env`: `FACTURAS_AUTH_PIN`, `FACTURAS_SESSION_SECRET`.
- GitHub Actions (`.github/workflows/deploy.yml`) buildea+pushea la imagen en
  cada push a `main`, pero NO reinicia el server (no es alcanzable desde la nube).

## Convenciones

- Toda la copy de UI en **español argentino (voseo)**: "Subí", "Ingresá".
- Los campos objetivo son 5: punto de venta, número de comprobante, CAE, importe,
  CUIT. Si agregás campos, sumá su regex en `parser.py` y su celda en el HTML.
- No versionar PDFs reales (son datos sensibles): `*.pdf` está en `.gitignore`.


## Voice and tone (writing as Mariano)

Before drafting ANY text that goes out under Mariano's name (emails, Teams messages, DMs, slide copy,
CV/portfolio prose, replies, nudges, status reports), read [VOICE.md](C:\Users\maria\Desktop\Proyectos\VOICE.md).

Non-negotiables from that file: no em-dashes, no semicolons, no emoji, no ellipsis, no intensifiers
(`very`/`really`/`significantly`), never invent a metric. Fact before ask, verdict first, emphasis by
number not adjective. Match his language (ES/EN) rather than switching it.
