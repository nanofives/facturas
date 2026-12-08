"""API del vigilante de feedback (contrato v1).

Contrato: `Proyectos/scripts/feedback-vigilante/CONTRATO.md`. Cuatro rutas bajo
`/api/vigilante/feedback` que lee el vigilante compartido de Happy:

  1. GET  /api/vigilante/feedback                         lista (solo metadatos)
  2. GET  /api/vigilante/feedback/{id}                    detalle
  3. GET  /api/vigilante/feedback/{id}/adjuntos/{ref}     bytes de un adjunto
  4. POST /api/vigilante/feedback/{id}/comentarios        comentar y/o cambiar estado

Autenticación: `Authorization: Bearer <FEEDBACK_VIGILANTE_TOKEN>`, comparado en
tiempo constante. Sin la variable (o con menos de 32 caracteres) las rutas dan
404, como si no existieran. Estas rutas no miran la sesión por PIN, y el token
no abre ninguna otra ruta de la app (las demás solo miran la sesión).

Quien entra con el token actúa como el admin: comenta a nombre de
`VIGILANTE_AUTHOR` con `author_is_admin: true` y la marca `via_vigilante: true`
guardada en el `feedback.json` del pedido. No manda la push de Home Assistant.

Esta app no tiene adjuntos en el feedback (el cuerpo es texto plano, sin
imágenes embebidas), así que `attachments` siempre es `[]` y la ruta 3 siempre
da 404 para un pedido existente.
"""

from __future__ import annotations

import hmac
import json
import os
import re
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

APP_ID = "facturas"
CONTRATO = 1
LIST_MAX = 500
MAX_BODY = 4000
MIN_TOKEN_LEN = 32
STATUSES = ("nuevo", "revision", "finalizado")
# Nombre visible del admin en el hilo. La app tiene un solo PIN y no guarda
# usuarios: el admin es Mariano.
VIGILANTE_AUTHOR = "Mariano"

_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_REF_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")

router = APIRouter(prefix="/api/vigilante/feedback")

# Lo completa main.configure() para no duplicar el almacenamiento del feedback.
_store: dict = {}


def configure(
    feedback_dir: Path,
    load: Callable[[Path], dict],
    write: Callable[[Path, dict], None],
) -> None:
    _store.update(dir=feedback_dir, load=load, write=write)


class VigilanteError(Exception):
    def __init__(self, status: int, code: str) -> None:
        self.status = status
        self.code = code


async def handle_error(_request: Request, exc: VigilanteError) -> JSONResponse:
    return JSONResponse({"error": exc.code}, status_code=exc.status)


def _check_token(request: Request) -> None:
    token = os.environ.get("FEEDBACK_VIGILANTE_TOKEN", "").strip()
    if len(token) < MIN_TOKEN_LEN:
        raise VigilanteError(404, "not_found")
    header = request.headers.get("authorization", "")
    scheme, _, given = header.partition(" ")
    ok = hmac.compare_digest(
        given.strip().encode("utf-8"), token.encode("utf-8")
    )
    if scheme.lower() != "bearer" or not ok:
        raise VigilanteError(401, "unauthorized")


# --------------------------------------------------------------- formato


def _iso(value: str | None) -> str | None:
    """Fecha guardada (ISO local sin zona) -> ISO 8601 con zona."""
    if not value:
        return None
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.astimezone()  # se guardó en la hora local del server
    if dt.utcoffset() == timezone.utc.utcoffset(None):
        return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    return dt.isoformat(timespec="seconds")


def _comment_meta(c: dict, pos: int) -> dict:
    return {
        # Los comentarios guardan un id desde siempre; si alguno no lo tiene,
        # se usa la posición (estable: el hilo solo crece al final).
        "id": str(c.get("id") or f"c{pos + 1}"),
        "authorIsAdmin": bool(c.get("author_is_admin")),
        "viaVigilante": bool(c.get("via_vigilante")),
        "createdAt": _iso(c.get("created_date")),
        "attachmentCount": 0,
    }


def _item_meta(meta: dict) -> dict:
    return {
        "id": meta.get("id"),
        "status": meta.get("status") or "nuevo",
        "createdAt": _iso(meta.get("created_date")),
        "updatedAt": _iso(meta.get("updated_date")),
        "authorIsAdmin": False,  # un solo PIN: quien deja feedback no es admin
        "page": meta.get("page") or None,
        "attachmentCount": 0,
        "comments": [
            _comment_meta(c, i) for i, c in enumerate(meta.get("comments") or [])
        ],
    }


def _item_detail(meta: dict) -> dict:
    out = _item_meta(meta)
    comments = meta.get("comments") or []
    for full, c in zip(out["comments"], comments):
        full.update(
            author=c.get("author_name") or "",
            bodyHtml=None,
            bodyText=c.get("body") or "",
            attachments=[],
        )
    out.update(
        subject=meta.get("subject") or "",
        author=meta.get("author_name") or "",
        bodyHtml=None,
        bodyText=meta.get("body") or "",
        attachments=[],
    )
    return out


def _dir(rec_id: str) -> Path:
    if not _ID_RE.match(rec_id):
        raise VigilanteError(404, "not_found")
    base: Path = _store["dir"]
    d = base / rec_id
    if not (d / "feedback.json").is_file():
        raise VigilanteError(404, "not_found")
    return d


def _load(d: Path) -> dict:
    try:
        return _store["load"](d)
    except (OSError, ValueError):
        raise VigilanteError(404, "not_found")


# ---------------------------------------------------------------- rutas


@router.get("")
def vig_list(request: Request) -> JSONResponse:
    _check_token(request)
    base: Path = _store["dir"]
    items = []
    if base.exists():
        dirs = sorted((p for p in base.iterdir() if p.is_dir()), reverse=True)
        for d in dirs:
            if len(items) >= LIST_MAX:
                break
            if not _ID_RE.match(d.name):
                continue
            try:
                items.append(_item_meta(_store["load"](d)))
            except (OSError, ValueError):
                continue
    return JSONResponse({"app": APP_ID, "contrato": CONTRATO, "items": items})


@router.get("/{rec_id}")
def vig_detail(request: Request, rec_id: str) -> JSONResponse:
    _check_token(request)
    d = _dir(rec_id)
    return JSONResponse(_item_detail(_load(d)))


@router.get("/{rec_id}/adjuntos/{ref}")
def vig_attachment(request: Request, rec_id: str, ref: str) -> JSONResponse:
    _check_token(request)
    _dir(rec_id)
    # El feedback de esta app no tiene adjuntos: ningún ref es válido.
    if not _REF_RE.match(ref) or ".." in ref:
        raise VigilanteError(404, "not_found")
    raise VigilanteError(404, "not_found")


@router.post("/{rec_id}/comentarios")
async def vig_comment(request: Request, rec_id: str) -> JSONResponse:
    _check_token(request)
    d = _dir(rec_id)
    try:
        datos = await request.json()
    except ValueError:
        raise VigilanteError(400, "bad_request")
    if not isinstance(datos, dict):
        raise VigilanteError(400, "bad_request")

    body = datos.get("body")
    status = datos.get("status")
    if body is not None and not isinstance(body, str):
        raise VigilanteError(400, "bad_request")
    if status is not None and status not in STATUSES:
        raise VigilanteError(400, "bad_request")
    if body is not None and len(body) > MAX_BODY:
        raise VigilanteError(400, "bad_request")
    cuerpo = (body or "").strip()
    if not cuerpo and status is None:
        raise VigilanteError(400, "bad_request")

    meta = _load(d)
    ahora = datetime.now().isoformat(timespec="seconds")
    if cuerpo:
        # Texto plano, igual que los comentarios de la pantalla: la UI lo
        # escapa al mostrarlo.
        meta.setdefault("comments", []).append(
            {
                "id": os.urandom(8).hex(),
                "body": cuerpo,
                "author_name": VIGILANTE_AUTHOR,
                "author_is_admin": True,
                "via_vigilante": True,
                "created_date": ahora,
            }
        )
    if status is not None:
        meta["status"] = status
    meta["updated_date"] = ahora
    _store["write"](d, meta)
    # Sin push a Home Assistant: es el admin escribiendo.
    return JSONResponse(_item_detail(meta))
