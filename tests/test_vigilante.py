import json

import pytest

from app import main

TOKEN = "t" * 40
AUTH = {"Authorization": f"Bearer {TOKEN}"}
RUTAS = [
    ("get", "/api/vigilante/feedback"),
    ("get", "/api/vigilante/feedback/{id}"),
    ("get", "/api/vigilante/feedback/{id}/adjuntos/x.png"),
    ("post", "/api/vigilante/feedback/{id}/comentarios"),
]


def login(client):
    r = client.post("/api/login", data={"pin": "1234"})
    assert r.status_code == 200


def crear(client, subject="No lee el CAE", body="Cuando subo la factura\nno sale el CAE"):
    r = client.post("/api/feedback", json={
        "subject": subject, "body": body, "page": "/", "author_name": "Gabriel",
    })
    assert r.status_code == 201
    return r.json()["id"]


@pytest.fixture
def token(monkeypatch):
    monkeypatch.setenv("FEEDBACK_VIGILANTE_TOKEN", TOKEN)


@pytest.fixture
def pedido(client):
    login(client)
    rec_id = crear(client)
    client.post(f"/api/feedback/{rec_id}/comentarios",
                json={"body": "Me pasa también", "author_name": "Gabriel"})
    client.cookies.clear()
    return rec_id


def llamar(client, metodo, ruta, rec_id, **kw):
    url = ruta.format(id=rec_id)
    if metodo == "post":
        kw.setdefault("json", {"status": "revision"})
    return getattr(client, metodo)(url, **kw)


# 1
@pytest.mark.parametrize("valor", [None, "corto"])
def test_sin_token_404(client, pedido, monkeypatch, valor):
    if valor is None:
        monkeypatch.delenv("FEEDBACK_VIGILANTE_TOKEN", raising=False)
    else:
        monkeypatch.setenv("FEEDBACK_VIGILANTE_TOKEN", valor)
    for metodo, ruta in RUTAS:
        r = llamar(client, metodo, ruta, pedido, headers={"Authorization": f"Bearer {valor}"})
        assert r.status_code == 404, ruta


# 2
@pytest.mark.parametrize("headers", [
    {},
    {"Authorization": "Bearer " + "x" * 40},
    {"Authorization": "Bearer " + TOKEN + "x"},
    {"Authorization": "Bearer " + TOKEN[:-1]},
    {"Authorization": "Basic " + TOKEN},
    {"Authorization": TOKEN},
])
def test_token_malo_401(client, pedido, token, headers):
    for metodo, ruta in RUTAS:
        r = llamar(client, metodo, ruta, pedido, headers=headers)
        assert r.status_code == 401, ruta
        assert r.json() == {"error": "unauthorized"}
        assert TOKEN not in r.text
        assert "set-cookie" not in r.headers


# 3
def test_lista_solo_metadatos(client, pedido, token):
    r = client.get("/api/vigilante/feedback", headers=AUTH)
    assert r.status_code == 200
    assert "set-cookie" not in r.headers
    d = r.json()
    assert d["app"] == "facturas" and d["contrato"] == 1
    [item] = d["items"]
    assert item["id"] == pedido
    assert item["status"] == "nuevo"
    assert item["authorIsAdmin"] is False
    assert item["page"] == "/"
    assert item["attachmentCount"] == 0
    assert item["createdAt"] and ("Z" in item["createdAt"] or "+" in item["createdAt"] or item["createdAt"].count("-") > 2)
    [c] = item["comments"]
    assert set(c) == {"id", "authorIsAdmin", "viaVigilante", "createdAt", "attachmentCount"}
    assert c["viaVigilante"] is False
    assert set(item) == {"id", "status", "createdAt", "updatedAt", "authorIsAdmin",
                         "page", "attachmentCount", "comments"}
    for texto in ("No lee el CAE", "Cuando subo", "Gabriel", "Me pasa"):
        assert texto not in r.text


def test_lista_orden_y_ids(client, token):
    login(client)
    a = crear(client, subject="uno")
    b = crear(client, subject="dos")
    client.cookies.clear()
    ids = [i["id"] for i in client.get("/api/vigilante/feedback", headers=AUTH).json()["items"]]
    assert ids == sorted([a, b], reverse=True)
    for i in ids:
        assert main.vigilante._ID_RE.match(i)


# 4
def test_detalle(client, pedido, token):
    r = client.get(f"/api/vigilante/feedback/{pedido}", headers=AUTH)
    assert r.status_code == 200
    d = r.json()
    assert d["subject"] == "No lee el CAE"
    assert d["author"] == "Gabriel"
    assert d["bodyHtml"] is None
    assert d["bodyText"] == "Cuando subo la factura\nno sale el CAE"
    assert d["attachments"] == []  # el feedback de Facturas no tiene adjuntos
    [c] = d["comments"]
    assert c["bodyText"] == "Me pasa también" and c["author"] == "Gabriel"
    assert c["attachments"] == [] and c["bodyHtml"] is None


def test_detalle_inexistente(client, token):
    assert client.get("/api/vigilante/feedback/no-existe", headers=AUTH).status_code == 404
    assert client.get("/api/vigilante/feedback/a.b", headers=AUTH).status_code == 404


def test_pedido_viejo_sin_ids(client, token):
    d = main.FEEDBACK_DIR / "20260101-000000-abcdef"
    d.mkdir()
    (d / "feedback.json").write_text(json.dumps({
        "id": d.name, "subject": "s", "body": "b", "status": "nuevo",
        "author_name": "x", "created_date": "2026-01-01T00:00:00",
        "comments": [{"body": "viejo", "author_name": "y", "created_date": "2026-01-01T01:00:00"}],
    }), "utf-8")
    r = client.get(f"/api/vigilante/feedback/{d.name}", headers=AUTH)
    assert r.status_code == 200
    c = r.json()["comments"][0]
    assert c["id"] == "c1" and c["viaVigilante"] is False and c["authorIsAdmin"] is False
    assert r.json()["updatedAt"] is None and r.json()["page"] is None


# 5
@pytest.mark.parametrize("ref", ["x.png", "..%2F..%2Ffeedback.json", "feedback.json",
                                 "..%5Cfeedback.json", "%2E%2E"])
# Un ".." literal lo normaliza el cliente HTTP antes de salir; se prueba codificado.
def test_adjunto_no_sale_del_pedido(client, pedido, token, ref):
    r = client.get(f"/api/vigilante/feedback/{pedido}/adjuntos/{ref}", headers=AUTH)
    assert r.status_code == 404
    assert "subject" not in r.text


def test_adjunto_de_otro_pedido(client, pedido, token):
    r = client.get(f"/api/vigilante/feedback/..%2F{pedido}/adjuntos/feedback.json", headers=AUTH)
    assert r.status_code == 404


# 6
def test_comentar_como_admin(client, pedido, token, monkeypatch):
    avisos = []
    monkeypatch.setattr(main, "notify_feedback", lambda *a: avisos.append(a))
    monkeypatch.setattr("app.notify.notify_feedback", lambda *a: avisos.append(a))
    r = client.post(f"/api/vigilante/feedback/{pedido}/comentarios", headers=AUTH,
                    json={"body": "Ya está, <b>probalo</b>", "status": "revision"})
    assert r.status_code == 200
    d = r.json()
    assert d["status"] == "revision"
    c = d["comments"][-1]
    assert c["authorIsAdmin"] is True and c["viaVigilante"] is True
    assert c["author"] == "Mariano" and c["bodyText"] == "Ya está, <b>probalo</b>"
    assert avisos == []
    guardado = json.loads((main.FEEDBACK_DIR / pedido / "feedback.json").read_text("utf-8"))
    assert guardado["status"] == "revision"
    assert guardado["comments"][-1]["via_vigilante"] is True
    assert guardado["comments"][0].get("via_vigilante") is None
    lista = client.get("/api/vigilante/feedback", headers=AUTH).json()["items"][0]
    assert [x["viaVigilante"] for x in lista["comments"]] == [False, True]


def test_solo_estado(client, pedido, token):
    r = client.post(f"/api/vigilante/feedback/{pedido}/comentarios", headers=AUTH,
                    json={"status": "finalizado"})
    assert r.status_code == 200 and r.json()["status"] == "finalizado"
    assert len(r.json()["comments"]) == 1


@pytest.mark.parametrize("cuerpo", [{}, {"body": "  "}, {"status": "otro"},
                                    {"body": "x" * 4001}, {"body": 5}, [], "texto"])
def test_comentar_400(client, pedido, token, cuerpo):
    r = client.post(f"/api/vigilante/feedback/{pedido}/comentarios", headers=AUTH, json=cuerpo)
    assert r.status_code == 400


# 7
def test_token_no_abre_rutas_normales(client, pedido, token):
    for metodo, ruta in [("get", "/api/feedback"), ("get", "/api/history"),
                         ("post", f"/api/feedback/{pedido}/comentarios"),
                         ("delete", f"/api/feedback/{pedido}")]:
        kw = {"json": {"body": "x"}} if metodo == "post" else {}
        r = getattr(client, metodo)(ruta, headers=AUTH, **kw)
        assert r.status_code == 401, ruta
    assert (main.FEEDBACK_DIR / pedido).is_dir()


def test_sesion_no_abre_rutas_vigilante(client, pedido, token):
    login(client)
    assert client.get("/api/feedback").status_code == 200
    for metodo, ruta in RUTAS:
        r = llamar(client, metodo, ruta, pedido)
        assert r.status_code == 401, ruta


def test_feedback_json_roto(client, token):
    d = main.FEEDBACK_DIR / "20260101-000000-roto00"
    d.mkdir()
    (d / "feedback.json").write_text("{no es json", "utf-8")
    assert client.get(f"/api/vigilante/feedback/{d.name}", headers=AUTH).status_code == 404
    assert client.get("/api/vigilante/feedback", headers=AUTH).json()["items"] == []
