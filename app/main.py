"""Facturas — desbloqueo y extracción de datos de facturas AFIP en PDF.

App FastAPI mínima:
  - Sirve una SPA de una sola página (app/static/index.html).
  - Protegida por un PIN (cookie de sesión firmada).
  - POST /api/parse recibe un PDF, lo desbloquea, extrae el texto e identifica
    punto de venta, número de comprobante, CAE, importe y CUIT.

Sin base de datos ni almacenamiento: cada PDF se procesa en memoria y se
descarta. Diseñada para vivir detrás de un Cloudflare Tunnel (sin puertos LAN).
"""

from __future__ import annotations

import os
from dataclasses import asdict
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware

from .parser import PdfLockedError, procesar_pdf

AUTH_PIN = os.environ.get("AUTH_PIN", "").strip()
SESSION_SECRET = os.environ.get("SESSION_SECRET", "dev-secret-cambiame")
MAX_UPLOAD_MB = int(os.environ.get("MAX_UPLOAD_MB", "25"))

STATIC_DIR = Path(__file__).parent / "static"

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
    if not _autenticado(request):
        raise HTTPException(status_code=401, detail="No autorizado")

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
    return JSONResponse(payload)


@app.get("/")
def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


app.mount("/static", StaticFiles(directory=STATIC_DIR), name="static")
