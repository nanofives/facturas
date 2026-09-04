"""Aviso al celular vía Home Assistant cuando alguien deja feedback.

El webhook es local a la LAN del server (ver
`SmartLife/ha-config/packages/feedback_apps.yaml`), así que no lleva token.

Fire-and-forget: el POST sale en un hilo aparte con timeout corto, así la
respuesta de la API no espera a HA ni falla si HA está caído. Usa `urllib` a
propósito para no sumar una dependencia nueva al requirements.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import urllib.error
import urllib.request

log = logging.getLogger(__name__)

_TIMEOUT = 3


def _post(url: str, payload: dict) -> None:
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=_TIMEOUT):
            pass
    except (urllib.error.URLError, OSError) as exc:
        log.warning("No se pudo avisar a Home Assistant: %s", exc)


def notify_feedback(tipo: str, autor: str, asunto: str, texto: str) -> None:
    """Manda la push. Sin HA_WEBHOOK_URL definida no hace nada (dev)."""
    url = os.environ.get("HA_WEBHOOK_URL", "").strip()
    if not url:
        return

    payload = {
        "app": os.environ.get("NOTIFY_APP_NAME", "facturas"),
        "autor": autor or "anónimo",
        "tipo": tipo,
        "asunto": asunto or "",
        "texto": texto or "",
        "url": os.environ.get("NOTIFY_APP_URL", "https://facturas.hcgb.com.ar/"),
    }
    threading.Thread(target=_post, args=(url, payload), daemon=True).start()
