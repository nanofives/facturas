"""Desbloqueo y extracción de datos de facturas AFIP/ARCA en PDF.

Flujo:
  1. `unlock_pdf`  — quita restricciones (owner-password / permisos) usando qpdf
     vía pikepdf. Devuelve una copia sin cifrar del PDF.
  2. `extract_text` / `extract_words` — extraen el texto plano y las palabras con
     coordenadas (PyMuPDF), sobre el PDF ya desbloqueado.
  3. `parse_factura` — identifica los campos de una factura argentina. Para las
     facturas de ARCA (layout de dos columnas donde el orden lineal del texto
     desordena etiquetas y valores) usa **coordenadas**: el valor está en la
     misma fila, a la derecha de su etiqueta (p. ej. punto de venta arriba a la
     derecha, CUIT del receptor arriba a la izquierda, CAE abajo a la derecha).
     Lo que no ubica por posición lo resuelve con expresiones regulares sobre el
     texto plano (otros facturadores / layouts de una columna).

Las facturas AFIP/ARCA se generan digitalmente (tienen capa de texto), así que
no usamos OCR. Si un PDF llega escaneado (sin texto), lo detectamos y avisamos.
"""

from __future__ import annotations

import io
import re
from dataclasses import dataclass, field

import fitz  # PyMuPDF
import pikepdf


class PdfLockedError(Exception):
    """El PDF necesita una contraseña de *usuario* para poder abrirse."""


def unlock_pdf(data: bytes, password: str = "") -> bytes:
    """Devuelve una copia del PDF sin cifrado ni restricciones.

    Las facturas suelen venir con "owner password" (bloquean copiar/imprimir
    pero se abren sin clave): pikepdf/qpdf las abre y al guardarlas sin
    parámetro de cifrado quedan desbloqueadas. Si el PDF tiene contraseña de
    *usuario* (hace falta para abrirlo), probamos con `password`; si no
    alcanza, levantamos PdfLockedError para pedirla en la UI.
    """
    try:
        with pikepdf.open(io.BytesIO(data), password=password) as pdf:
            out = io.BytesIO()
            pdf.save(out)  # sin `encryption=` → se guarda desbloqueado
            return out.getvalue()
    except pikepdf.PasswordError as exc:  # noqa: F841
        raise PdfLockedError() from exc


def extract_text(data: bytes) -> str:
    """Extrae todo el texto del PDF (que ya debe estar desbloqueado)."""
    parts: list[str] = []
    with fitz.open(stream=data, filetype="pdf") as doc:
        for page in doc:
            parts.append(page.get_text("text"))
    return "\n".join(parts)


def extract_words(data: bytes) -> tuple[list, float, float]:
    """Palabras con coordenadas (x0, y0, x1, y1, texto, ...) de la 1ª página.

    Alcanza con la primera página: en ARCA el Original/Duplicado/Triplicado
    repiten los mismos datos.
    """
    with fitz.open(stream=data, filetype="pdf") as doc:
        if doc.page_count == 0:
            return [], 0.0, 0.0
        page = doc[0]
        return page.get_text("words"), page.rect.width, page.rect.height


# --- Expresiones regulares (tolerantes a saltos de línea y espacios) ---------

_CUIT_ANY = re.compile(r"(?<!\d)(\d{2}[-\s]?\d{8}[-\s]?\d)(?!\d)")
# Etiqueta del receptor en las facturas AFIP: "CUIT/CUIL" (el emisor es "CUIT").
_CUIT_RECEPTOR = re.compile(
    r"C\.?\s*U\.?\s*I\.?\s*T\.?\s*/\s*C\.?\s*U\.?\s*I\.?\s*L\.?[^\d]{0,8}(\d{2}[-\s]?\d{8}[-\s]?\d)",
    re.I,
)
# DNI del receptor (facturas B/C a consumidor final o persona): "DNI: 12.345.678",
# "Documento: 12345678", "Nro. Doc.: 12345678". Acepta 7-8 dígitos con o sin puntos.
_DNI = re.compile(
    r"(?:D\.?\s*N\.?\s*I\.?|Documento|Nro\.?\s*Doc\.?)"
    r"[^\d]{0,10}(\d{1,2}(?:\.\d{3}){2}|\d{7,8})(?!\d)",
    re.I,
)
_PV_LABEL = re.compile(r"P(?:un)?to\.?\s*(?:de\s+)?Venta[^\d]{0,10}(\d{1,5})", re.I)
_COMP_LABEL = re.compile(
    r"Comp(?:\.|robante)?\s*(?:Nro\.?|N[°ºo]|N[uú]mero)?[^\d]{0,10}(\d{1,8})", re.I
)
# "0003-00000123" (punto de venta - número), variante del encabezado.
_PV_COMP_COMBO = re.compile(r"(?<!\d)(\d{4,5})\s*[-–]\s*(\d{8})(?!\d)")
# CAE: "CAE", "C.A.E." (con puntos/espacios), "CAEA" o "Código de Autorización".
# El número es de 14 dígitos.
_CAE = re.compile(
    r"(?<![A-Za-z])(?:C\.?\s*A\.?\s*E\.?\s*A?|C[óo]d(?:igo)?\.?\s+de\s+Autorizaci[óo]n)"
    r"[^\d]{0,30}(?<!\d)(\d{14})(?!\d)",
    re.I | re.S,
)
# Fallback: cualquier número aislado de 14 dígitos (el CAE suele ser el único).
_CAE_ANY = re.compile(r"(?<!\d)(\d{14})(?!\d)")
# Vto del CAE (no confundir con "Vto. para el pago"): exigimos que mencione CAE.
_CAE_VTO = re.compile(
    r"(?:Vto\.?|Vencimiento)\s*(?:de\s+|del\s+)?CAE[^\d]{0,25}(\d{2}/\d{2}/\d{4})",
    re.I | re.S,
)
# Monto argentino: "1.234,56", "1234,56" o "12,00" (con o sin separador de miles).
_MONTO_SUB = r"(?:\d{1,3}(?:\.\d{3})+,\d{2}|\d+,\d{2})"
_IMPORTE_LABEL = re.compile(r"Importe\s+Total[^\d]{0,20}\$?\s*(" + _MONTO_SUB + r")", re.I)
_TOTAL_LABEL = re.compile(r"\bTotal\b[^\d]{0,12}\$?\s*(" + _MONTO_SUB + r")", re.I)
_MONTO_ANY = re.compile(r"\$?\s*(" + _MONTO_SUB + r")")
# Código de comprobante AFIP → tipo (01 Fact A, 06 Fact B, 11 Fact C, etc.)
_COD = re.compile(r"C[óo]d(?:igo)?\.?\s*0?(\d{1,3})", re.I)

_COD_TIPO = {
    "1": "Factura A", "2": "Nota de Débito A", "3": "Nota de Crédito A",
    "6": "Factura B", "7": "Nota de Débito B", "8": "Nota de Crédito B",
    "11": "Factura C", "12": "Nota de Débito C", "13": "Nota de Crédito C",
    "51": "Factura M", "81": "Tique Factura A", "82": "Tique Factura B",
    "83": "Tique", "201": "Factura de Crédito MiPyME A",
    "206": "Factura de Crédito MiPyME B", "211": "Factura de Crédito MiPyME C",
}


@dataclass
class FacturaData:
    punto_venta: str | None = None
    numero_comprobante: str | None = None
    cae: str | None = None
    cae_vto: str | None = None
    importe_total: str | None = None
    cuit_emisor: str | None = None
    cuit_receptor: str | None = None
    dni_receptor: str | None = None
    cuits_detectados: list[str] = field(default_factory=list)
    tipo: str | None = None
    warnings: list[str] = field(default_factory=list)
    texto: str = ""


def _norm_cuit(raw: str) -> str:
    d = re.sub(r"\D", "", raw)
    return f"{d[:2]}-{d[2:10]}-{d[10]}" if len(d) == 11 else raw


def _norm_dni(raw: str) -> str:
    return re.sub(r"\D", "", raw)


def _monto_a_float(s: str) -> float:
    return float(s.replace(".", "").replace(",", "."))


def _find_importe(text: str) -> tuple[str | None, bool]:
    """Devuelve (importe, confiable). Prioriza la etiqueta "Importe Total"."""
    m = _IMPORTE_LABEL.search(text)
    if m:
        return m.group(1), True
    # Primer monto que aparezca justo después de "Importe Total".
    lbl = re.search(r"Importe\s+Total", text, re.I)
    if lbl:
        mm = _MONTO_ANY.search(text, lbl.end(), lbl.end() + 60)
        if mm:
            return mm.group(1), True
    # "Total" rotulado (última aparición, suele ser el total final): confianza media.
    tots = list(_TOTAL_LABEL.finditer(text))
    if tots:
        return tots[-1].group(1), False
    # Sin etiqueta: monto más alto (baja confianza).
    montos = _MONTO_ANY.findall(text)
    if montos:
        return max(montos, key=_monto_a_float), False
    return None, False


# --- Extracción por coordenadas (layout ARCA) --------------------------------
# En las facturas de ARCA el valor está en la misma fila (mismo `y`) que su
# etiqueta, a la derecha; el orden lineal del texto los mezcla, así que los
# emparejamos por posición.

_ROW_TOL = 3.5
_RE_NUM5 = re.compile(r"\d{1,5}")
_RE_NUM8 = re.compile(r"\d{1,8}")
_RE_CUIT_TOK = re.compile(r"\d{2}-?\d{8}-?\d")
_RE_DNI_TOK = re.compile(r"\d{1,3}(?:\.\d{3}){2}|\d{7,8}")
_RE_MONTO_TOK = re.compile(r"\d{1,3}(?:\.\d{3})+,\d{2}|\d+,\d{2}")
_RE_CAE_TOK = re.compile(r"\d{14}")
_RE_FECHA_TOK = re.compile(r"\d{2}/\d{2}/\d{4}")


def _group_rows(words: list) -> list[dict]:
    """Agrupa las palabras (x0, y0, x1, y1, texto, ...) en filas por su `y`."""
    rows: list[dict] = []
    for w in sorted(words, key=lambda w: (w[1], w[0])):
        x0, y0, t = w[0], w[1], (w[4] or "").strip()
        if not t:
            continue
        if rows and abs(rows[-1]["y"] - y0) <= _ROW_TOL:
            rows[-1]["toks"].append((x0, t))
        else:
            rows.append({"y": y0, "toks": [(x0, t)]})
    for r in rows:
        r["toks"].sort()
    return rows


def _value_right_of(row: dict, label_re, value_re):
    """En una fila, ubica la etiqueta y devuelve (valor, x0_etiqueta) del primer
    token a su derecha que matchee `value_re`. None si no aparece."""
    toks = row["toks"]
    joined = " ".join(t for _, t in toks)
    m = label_re.search(joined)
    if not m:
        return None
    offs, pos = [], 0
    for _, t in toks:
        offs.append(pos)
        pos += len(t) + 1
    label_idx = max((i for i, o in enumerate(offs) if o <= m.start()), default=0)
    start_idx = next((i for i, o in enumerate(offs) if o >= m.end()), len(toks))
    for _, t in toks[start_idx:]:
        if value_re.fullmatch(t):
            return t, toks[label_idx][0]
    return None


def _first(rows: list[dict], label_re, value_re):
    """Primer (valor, x0) encontrado recorriendo las filas de arriba hacia abajo."""
    for row in rows:
        h = _value_right_of(row, label_re, value_re)
        if h:
            return h
    return None


def _tokens_xy(words: list) -> list[tuple[float, float, str]]:
    """[(x_centro, y_centro, texto)] de cada palabra no vacía."""
    return [
        ((w[0] + w[2]) / 2.0, (w[1] + w[3]) / 2.0, (w[4] or "").strip())
        for w in words
        if (w[4] or "").strip()
    ]


def _nearest_cuit(words: list, anchor_re, exclude: set) -> str | None:
    """CUIT más cercano (distancia Manhattan) a la primera etiqueta que matchee
    `anchor_re`, excluyendo los CUIT de `exclude`. Sirve de fallback cuando el
    valor no está justo a la derecha de su etiqueta."""
    toks = _tokens_xy(words)
    anchor = next(((x, y) for x, y, t in toks if anchor_re.search(t)), None)
    if not anchor:
        return None
    cands = [
        (abs(x - anchor[0]) + abs(y - anchor[1]), _norm_cuit(t))
        for x, y, t in toks
        if _RE_CUIT_TOK.fullmatch(t) and _norm_cuit(t) not in exclude
    ]
    return min(cands)[1] if cands else None


def _extract_spatial(words: list, page_w: float) -> dict:
    """Campos ubicados por posición en facturas ARCA (best-effort)."""
    out: dict = {}
    if not words:
        return out
    rows = _group_rows(words)

    h = _first(rows, re.compile(r"Punto\s+de\s+Venta", re.I), _RE_NUM5)
    if h:
        out["punto_venta"] = h[0].zfill(5)
    h = _first(rows, re.compile(r"Comp\.?\s*(?:Nro|N[°ºo])", re.I), _RE_NUM8)
    if h:
        out["numero_comprobante"] = h[0].zfill(8)

    # CUIT: en ARCA el emisor está a la derecha y el receptor a la izquierda.
    # Solo confiamos en la posición si hay un CUIT claramente a la derecha (layout
    # de dos columnas); si no, dejamos que lo resuelva el fallback por texto.
    mid = page_w * 0.5
    cuit_der = cuit_izq = None
    for row in rows:
        h = _value_right_of(row, re.compile(r"CUIT", re.I), _RE_CUIT_TOK)
        if not h:
            continue
        if h[1] > mid and cuit_der is None:
            cuit_der = _norm_cuit(h[0])
        elif h[1] <= mid and cuit_izq is None:
            cuit_izq = _norm_cuit(h[0])
    if cuit_der:
        out["cuit_emisor"] = cuit_der
        if cuit_izq and cuit_izq != cuit_der:
            out["cuit_receptor"] = cuit_izq
    # Fallback por cercanía: si hay emisor pero el receptor no cayó por el split
    # izquierda/derecha, tomar el CUIT más cercano a la etiqueta del receptor
    # (CUIT/CUIL, o su bloque "Apellido y Nombre / Razón Social").
    if out.get("cuit_emisor") and not out.get("cuit_receptor"):
        for anchor_re in (
            re.compile(r"CUIT\s*/\s*CUIL|CUIL", re.I),
            re.compile(r"Apellido", re.I),
        ):
            rc = _nearest_cuit(words, anchor_re, {out["cuit_emisor"]})
            if rc:
                out["cuit_receptor"] = rc
                break

    h = _first(rows, re.compile(r"\bDNI\b|Documento|Nro\.?\s*Doc", re.I), _RE_DNI_TOK)
    if h:
        out["dni_receptor"] = _norm_dni(h[0])

    h = _first(rows, re.compile(r"Importe\s+Total", re.I), _RE_MONTO_TOK)
    if h:
        out["importe_total"] = h[0]

    h = _first(rows, re.compile(r"C\.?\s*A\.?\s*E", re.I), _RE_CAE_TOK)
    if h:
        out["cae"] = h[0]
    h = _first(rows, re.compile(r"Vto\.?\s*(?:de\s+|del\s+)?CAE", re.I), _RE_FECHA_TOK)
    if h:
        out["cae_vto"] = h[0]
    return out


def parse_factura(text: str, words: list | None = None, page_w: float = 0.0) -> FacturaData:
    """Extrae los campos de una factura ya desbloqueada.

    Primero ubica los campos por coordenadas (layout ARCA) y, para lo que no
    encuentre, cae a expresiones regulares sobre el texto plano.
    """
    r = FacturaData(texto=text)

    letras = sum(c.isalnum() for c in text)
    if letras < 20:
        r.warnings.append(
            "El PDF casi no tiene texto: probablemente sea una imagen escaneada. "
            "Esta herramienta lee facturas digitales (con texto). Para escaneadas "
            "haría falta habilitar OCR."
        )
        return r

    # 1) Extracción por coordenadas (ARCA).
    sp = _extract_spatial(words or [], page_w)
    r.punto_venta = sp.get("punto_venta")
    r.numero_comprobante = sp.get("numero_comprobante")
    r.cuit_emisor = sp.get("cuit_emisor")
    r.cuit_receptor = sp.get("cuit_receptor")
    r.dni_receptor = sp.get("dni_receptor")
    r.cae = sp.get("cae")
    r.cae_vto = sp.get("cae_vto")
    r.importe_total = sp.get("importe_total")

    # 2) Todos los CUIT del texto (listado auxiliar, siempre).
    todos: list[str] = []
    for m in _CUIT_ANY.finditer(text):
        c = _norm_cuit(m.group(1))
        if len(re.sub(r"\D", "", c)) == 11 and c not in todos:
            todos.append(c)
    r.cuits_detectados = todos

    # 3) Fallback por texto para lo que la extracción espacial no encontró.
    if not r.cuit_emisor or not r.cuit_receptor:
        recep_m = _CUIT_RECEPTOR.search(text)
        recep_cuit = _norm_cuit(recep_m.group(1)) if recep_m else None
        emisor = r.cuit_emisor or (todos[0] if todos else None)
        if recep_cuit and emisor == recep_cuit and len(todos) > 1:
            emisor = next((c for c in todos if c != recep_cuit), emisor)
        r.cuit_emisor = r.cuit_emisor or emisor
        if not r.cuit_receptor:
            if recep_cuit and recep_cuit != r.cuit_emisor:
                r.cuit_receptor = recep_cuit
            else:
                r.cuit_receptor = next((c for c in todos if c != r.cuit_emisor), None)

    if not r.dni_receptor:
        dni_m = _DNI.search(text)
        if dni_m:
            r.dni_receptor = _norm_dni(dni_m.group(1))

    if not r.punto_venta or not r.numero_comprobante:
        pv = _PV_LABEL.search(text)
        comp = _COMP_LABEL.search(text)
        if pv and not r.punto_venta:
            r.punto_venta = pv.group(1).zfill(5)
        if comp and not r.numero_comprobante:
            r.numero_comprobante = comp.group(1).zfill(8)
        if not (r.punto_venta and r.numero_comprobante):
            combo = _PV_COMP_COMBO.search(text)
            if combo:
                r.punto_venta = r.punto_venta or combo.group(1).zfill(5)
                r.numero_comprobante = r.numero_comprobante or combo.group(2).zfill(8)

    if not r.cae:
        cae = _CAE.search(text)
        if cae:
            r.cae = cae.group(1)
        else:
            candidatos = list(dict.fromkeys(_CAE_ANY.findall(text)))
            if len(candidatos) == 1:
                r.cae = candidatos[0]
            elif candidatos:
                r.cae = candidatos[-1]  # el CAE suele ir cerca del final
                r.warnings.append(
                    "No se encontró la etiqueta del CAE; se tomó un número de 14 "
                    "dígitos del documento. Verificá el valor."
                )
    if not r.cae_vto:
        vto = _CAE_VTO.search(text)
        if vto:
            r.cae_vto = vto.group(1)

    if not r.importe_total:
        r.importe_total, imp_confiable = _find_importe(text)
        if r.importe_total and not imp_confiable:
            r.warnings.append(
                'No se encontró la etiqueta "Importe Total" con certeza; se tomó '
                "una estimación del total. Verificá el valor."
            )

    # Tipo de comprobante (best-effort).
    cod = _COD.search(text)
    if cod and cod.group(1) in _COD_TIPO:
        r.tipo = f"{_COD_TIPO[cod.group(1)]} (cód. {cod.group(1)})"

    faltantes = [
        etiqueta
        for etiqueta, valor in (
            ("punto de venta", r.punto_venta),
            ("número de comprobante", r.numero_comprobante),
            ("CAE", r.cae),
            ("importe", r.importe_total),
            ("CUIT", r.cuit_emisor),
        )
        if not valor
    ]
    if faltantes:
        r.warnings.append(
            "No se pudo identificar automáticamente: "
            + ", ".join(faltantes)
            + ". Revisá el texto extraído abajo."
        )
    return r


def procesar_pdf(data: bytes, password: str = "") -> FacturaData:
    """Pipeline completo: desbloquear → extraer texto + coordenadas → parsear."""
    desbloqueado = unlock_pdf(data, password=password)
    texto = extract_text(desbloqueado)
    words, page_w, _ = extract_words(desbloqueado)
    return parse_factura(texto, words, page_w)
