"""Facturas — desbloqueo y extracción de datos de facturas AFIP en PDF.

App FastAPI mínima:
  - Sirve una SPA de una sola página (app/static/index.html).
  - Protegida por un PIN (cookie de sesión firmada).
  - POST /api/parse recibe un PDF, lo desbloquea, extrae el texto e identifica
    punto de venta, número de comprobante, CAE, importe y CUIT.

Historial: guarda las últimas N facturas procesadas (PDF original + texto
extraído + campos) bajo DATA_DIR/history, como referencia y para depurar la
detección. Se puede consultar, descargar el PDF y borrar. Diseñada para vivir
detrás de un Cloudflare Tunnel (sin puertos LAN).
"""

from __future__ import annotations

import json
import os
import re
import shutil
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from starlette.middleware.sessions import SessionMiddleware

from . import vigilante
from .notify import notify_feedback
from .parser import PdfLockedError, procesar_pdf

AUTH_PIN = os.environ.get("AUTH_PIN", "").strip()
SESSION_SECRET = os.environ.get("SESSION_SECRET", "dev-secret-cambiame")
MAX_UPLOAD_MB = int(os.environ.get("MAX_UPLOAD_MB", "25"))

DATA_DIR = Path(os.environ.get("DATA_DIR") or (Path(__file__).parent.parent / "data"))
HISTORY_DIR = DATA_DIR / "history"
HISTORY_MAX = int(os.environ.get("HISTORY_MAX", "30"))
FEEDBACK_DIR = DATA_DIR / "feedback"
try:
    HISTORY_DIR.mkdir(parents=True, exist_ok=True)
    FEEDBACK_DIR.mkdir(parents=True, exist_ok=True)
except OSError:
    pass

STATIC_DIR = Path(__file__).parent / "static"
_ID_RE = re.compile(r"^[0-9A-Za-z-]{1,40}$")

app = FastAPI(title="Facturas", docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(
    SessionMiddleware,
    secret_key=SESSION_SECRET,
    session_cookie="facturas_session",
    https_only=True,
    same_site="lax",
    max_age=60 * 60 * 12,  # 12 h
)


def _autenticado(request: Request) -> bool:
    # Si no se configuró un PIN, la app queda abierta (se avisa en /api/config).
    return not AUTH_PIN or bool(request.session.get("auth"))


def _require_auth(request: Request) -> None:
    if not _autenticado(request):
        raise HTTPException(status_code=401, detail="No autorizado")


def _resumen(meta: dict) -> dict:
    """Campos livianos para el listado del historial (sin el texto crudo)."""
    return {
        k: meta.get(k)
        for k in (
            "id", "fecha", "archivo", "punto_venta", "numero_comprobante",
            "cae", "importe_total", "cuit_emisor", "cuit_receptor",
            "dni_receptor", "tipo",
        )
    } | {"warnings": len(meta.get("warnings") or [])}


def _save_history(filename: str, pdf: bytes, payload: dict) -> str | None:
    """Guarda una entrada del historial y poda las más viejas. Best-effort."""
    try:
        rec_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + os.urandom(3).hex()
        d = HISTORY_DIR / rec_id
        d.mkdir(parents=True, exist_ok=True)
        (d / "factura.pdf").write_bytes(pdf)
        meta = dict(payload)
        meta["id"] = rec_id
        meta["fecha"] = datetime.now().isoformat(timespec="seconds")
        meta["archivo"] = filename
        (d / "meta.json").write_text(json.dumps(meta, ensure_ascii=False), "utf-8")
        _prune_history()
        return rec_id
    except OSError:
        return None


def _prune_history() -> None:
    entradas = sorted(
        (p for p in HISTORY_DIR.iterdir() if p.is_dir()), reverse=True
    )
    for viejo in entradas[HISTORY_MAX:]:
        shutil.rmtree(viejo, ignore_errors=True)


def _list_history() -> list[dict]:
    if not HISTORY_DIR.exists():
        return []
    out = []
    for d in sorted((p for p in HISTORY_DIR.iterdir() if p.is_dir()), reverse=True):
        try:
            meta = json.loads((d / "meta.json").read_text("utf-8"))
            out.append(_resumen(meta))
        except (OSError, ValueError):
            continue
    return out


def _dir_for(rec_id: str) -> Path:
    if not _ID_RE.match(rec_id):
        raise HTTPException(status_code=404, detail="No encontrado")
    d = HISTORY_DIR / rec_id
    if not d.is_dir():
        raise HTTPException(status_code=404, detail="No encontrado")
    return d


# ----------------------------------------------------------------- feedback
#
# Mismo patrón que el historial: un directorio por entrada bajo DATA_DIR, sin
# base de datos. El ciclo de vida es el de Historias Clínicas:
#   nuevo -> revision (ya lo trabajé, validalo) -> finalizado (confirmado).
# Acá hay un solo PIN, así que no hay dos roles: quien entra puede mover
# cualquier estado. El campo `author_is_admin` de los comentarios queda en
# False siempre, y existe sólo para que el formato sea el mismo que el de HCGB.

FEEDBACK_STATUS = ("nuevo", "revision", "finalizado")
MAX_TEXTO = 4000


class FeedbackNuevo(BaseModel):
    subject: str = Field(min_length=1, max_length=200)
    body: str = Field(min_length=1, max_length=MAX_TEXTO)
    page: str = Field(default="", max_length=200)
    author_name: str = Field(default="", max_length=80)


class ComentarioNuevo(BaseModel):
    body: str = Field(default="", max_length=MAX_TEXTO)
    status: str | None = None
    author_name: str = Field(default="", max_length=80)


def _feedback_dir(rec_id: str) -> Path:
    if not _ID_RE.match(rec_id):
        raise HTTPException(status_code=404, detail="No encontrado")
    d = FEEDBACK_DIR / rec_id
    if not d.is_dir():
        raise HTTPException(status_code=404, detail="No encontrado")
    return d


def _write_feedback(d: Path, meta: dict) -> None:
    """Escritura atómica: nunca queda un JSON a medio escribir."""
    tmp = d / "feedback.json.tmp"
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), "utf-8")
    tmp.replace(d / "feedback.json")


def _load_feedback(d: Path) -> dict:
    return json.loads((d / "feedback.json").read_text("utf-8"))


def _list_feedback() -> list[dict]:
    if not FEEDBACK_DIR.exists():
        return []
    out = []
    for d in sorted((p for p in FEEDBACK_DIR.iterdir() if p.is_dir()), reverse=True):
        try:
            out.append(_load_feedback(d))
        except (OSError, ValueError):
            continue
    return out


@app.get("/healthz")
def healthz() -> dict:
    return {"ok": True}


@app.get("/api/config")
def config(request: Request) -> dict:
    return {"pin_requerido": bool(AUTH_PIN), "autenticado": _autenticado(request)}


@app.post("/api/login")
async def login(request: Request, pin: str = Form(...)) -> JSONResponse:
    if not AUTH_PIN:
        return JSONResponse({"ok": True})
    if pin.strip() != AUTH_PIN:
        raise HTTPException(status_code=401, detail="PIN incorrecto")
    request.session["auth"] = True
    return JSONResponse({"ok": True})


@app.post("/api/logout")
async def logout(request: Request) -> JSONResponse:
    request.session.clear()
    return JSONResponse({"ok": True})


@app.post("/api/parse")
async def parse(
    request: Request,
    file: UploadFile = File(...),
    password: str = Form(""),
) -> JSONResponse:
    _require_auth(request)

    nombre = (file.filename or "").lower()
    if not nombre.endswith(".pdf"):
        raise HTTPException(status_code=400, detail="El archivo debe ser un PDF.")

    data = await file.read()
    if len(data) > MAX_UPLOAD_MB * 1024 * 1024:
        raise HTTPException(
            status_code=413, detail=f"El PDF supera los {MAX_UPLOAD_MB} MB."
        )
    if not data:
        raise HTTPException(status_code=400, detail="El archivo está vacío.")

    try:
        resultado = procesar_pdf(data, password=password)
    except PdfLockedError:
        raise HTTPException(
            status_code=422,
            detail=(
                "El PDF está protegido con una contraseña de apertura. "
                "Ingresá la contraseña e intentá de nuevo."
            ),
        )
    except Exception as exc:  # noqa: BLE001
        raise HTTPException(status_code=422, detail=f"No se pudo procesar el PDF: {exc}")

    payload = asdict(resultado)
    payload["archivo"] = file.filename
    payload["id"] = _save_history(file.filename or "factura.pdf", data, payload)
    return JSONResponse(payload)


@app.get("/api/history")
def history(request: Request) -> JSONResponse:
    _require_auth(request)
    return JSONResponse(_list_history())


@app.get("/api/history/{rec_id}")
def history_item(request: Request, rec_id: str) -> JSONResponse:
    _require_auth(request)
    d = _dir_for(rec_id)
    meta = json.loads((d / "meta.json").read_text("utf-8"))
    return JSONResponse(meta)


@app.get("/api/history/{rec_id}/pdf")
def history_pdf(request: Request, rec_id: str) -> FileResponse:
    _require_auth(request)
    d = _dir_for(rec_id)
    return FileResponse(d / "factura.pdf", media_type="application/pdf",
                        filename=f"{rec_id}.pdf")


@app.delete("/api/history/{rec_id}")
def history_delete(request: Request, rec_id: str) -> JSONResponse:
    _require_auth(request)
    shutil.rmtree(_dir_for(rec_id), ignore_errors=True)
    return JSONResponse({"ok": True})


@app.post("/api/feedback")
def feedback_create(request: Request, datos: FeedbackNuevo) -> JSONResponse:
    _require_auth(request)

    rec_id = datetime.now().strftime("%Y%m%d-%H%M%S") + "-" + os.urandom(3).hex()
    ahora = datetime.now().isoformat(timespec="seconds")
    autor = datos.author_name.strip() or "anónimo"
    meta = {
        "id": rec_id,
        "subject": datos.subject.strip(),
        "body": datos.body.strip(),
        "page": datos.page.strip(),
        "status": "nuevo",
        "comments": [],
        "author_name": autor,
        "created_date": ahora,
        "updated_date": ahora,
    }
    try:
        d = FEEDBACK_DIR / rec_id
        d.mkdir(parents=True, exist_ok=True)
        _write_feedback(d, meta)
    except OSError as exc:
        raise HTTPException(status_code=500, detail=f"No se pudo guardar: {exc}")

    notify_feedback("alta", autor, meta["subject"], meta["body"])
    return JSONResponse(meta, status_code=201)


@app.get("/api/feedback")
def feedback_list(request: Request) -> JSONResponse:
    _require_auth(request)
    return JSONResponse(_list_feedback())


@app.post("/api/feedback/{rec_id}/comentarios")
def feedback_comment(request: Request, rec_id: str, datos: ComentarioNuevo) -> JSONResponse:
    """Agrega un comentario al hilo y/o mueve el estado, en una sola operación."""
    _require_auth(request)

    cuerpo = datos.body.strip()
    if datos.status is not None and datos.status not in FEEDBACK_STATUS:
        raise HTTPException(status_code=400, detail="Estado inválido.")
    if not cuerpo and datos.status is None:
        raise HTTPException(status_code=400, detail="No hay nada para actualizar.")

    d = _feedback_dir(rec_id)
    meta = _load_feedback(d)
    ahora = datetime.now().isoformat(timespec="seconds")
    autor = datos.author_name.strip() or "anónimo"

    if cuerpo:
        meta.setdefault("comments", []).append(
            {
                "id": os.urandom(8).hex(),
                "body": cuerpo,
                "author_name": autor,
                # Una sola persona por PIN: no hay rol de admin que distinguir.
                "author_is_admin": False,
                "created_date": ahora,
            }
        )
    if datos.status is not None:
        meta["status"] = datos.status
    meta["updated_date"] = ahora
    _write_feedback(d, meta)

    if cuerpo:
        notify_feedback("comentario", autor, meta.get("subject", ""), cuerpo)
    return JSONResponse(meta)


@app.delete("/api/feedback/{rec_id}")
def feedback_delete(request: Request, rec_id: str) -> JSONResponse:
    _require_auth(request)
    shutil.rmtree(_feedback_dir(rec_id), ignore_errors=True)
    return JSONResponse({"ok": True})


# API del vigilante de feedback (contrato v1): rutas con token propio, fuera
# del login por PIN. Apagada (404) hasta que exista FEEDBACK_VIGILANTE_TOKEN.
vigilante.configure(FEEDBACK_DIR, _load_feedback, _write_feedback)
app.add_exception_handler(vigilante.VigilanteError, vigilante.handle_error)
app.include_router(vigilante.router)


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
