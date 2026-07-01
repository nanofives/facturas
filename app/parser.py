"""Desbloqueo y extracción de datos de facturas AFIP/ARCA en PDF.

Flujo:
  1. `unlock_pdf`  — quita restricciones (owner-password / permisos) usando qpdf
     vía pikepdf. Devuelve una copia sin cifrar del PDF.
  2. `extract_text` — extrae el texto con PyMuPDF (funciona sobre el PDF ya
     desbloqueado).
  3. `parse_factura` — identifica los campos de una factura argentina con
     expresiones regulares tolerantes: punto de venta, número de comprobante,
     CAE, importe total y CUIT.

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
_CAE_VTO = re.compile(
    r"(?:Vto\.?|Vencimiento)[^\d]{0,25}(\d{2}/\d{2}/\d{4})", re.I | re.S
)
# Monto argentino: "1.234,56", "1234,56" o "12,00" (con o sin separador de miles).
_MONTO_SUB = r"(?:\d{1,3}(?:\.\d{3})+,\d{2}|\d+,\d{2})"
_IMPORTE_LABEL = re.compile(r"Importe\s+Total[^\d]{0,20}\$?\s*(" + _MONTO_SUB + r")", re.I)
_TOTAL_LABEL = re.compile(r"\bTotal\b[^\d]{0,12}\$?\s*(" + _MONTO_SUB + r")", re.I)
_MONTO_ANY = re.compile(r"\$?\s*(" + _MONTO_SUB + r")")
# Código de comprobante AFIP → tipo (01 Fact A, 06 Fact B, 11 Fact C, etc.)
_COD = re.compile(r"C[oó]d(?:igo)?\.?\s*0?(\d{1,3})", re.I)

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


def parse_factura(text: str) -> FacturaData:
    """Extrae los campos de una factura a partir del texto ya desbloqueado."""
    r = FacturaData(texto=text)

    letras = sum(c.isalnum() for c in text)
    if letras < 20:
        r.warnings.append(
            "El PDF casi no tiene texto: probablemente sea una imagen escaneada. "
            "Esta herramienta lee facturas digitales (con texto). Para escaneadas "
            "haría falta habilitar OCR."
        )
        return r

    # CUITs: todos los detectados (en orden de aparición, deduplicados).
    todos: list[str] = []
    for m in _CUIT_ANY.finditer(text):
        c = _norm_cuit(m.group(1))
        if len(re.sub(r"\D", "", c)) == 11 and c not in todos:
            todos.append(c)
    r.cuits_detectados = todos

    # Diferenciar emisor vs receptor:
    #  - Emisor: el primero por posición (su bloque va arriba en la factura).
    #  - Receptor: la etiqueta específica "CUIT/CUIL" si existe y difiere del
    #    emisor; si no, el siguiente CUIT distinto por orden de aparición.
    recep_m = _CUIT_RECEPTOR.search(text)
    recep_cuit = _norm_cuit(recep_m.group(1)) if recep_m else None

    emisor = todos[0] if todos else None
    # Si la etiqueta de receptor coincide con el "primero", el orden estaba
    # invertido: el emisor es el otro CUIT.
    if recep_cuit and emisor == recep_cuit and len(todos) > 1:
        emisor = next((c for c in todos if c != recep_cuit), emisor)
    r.cuit_emisor = emisor

    if recep_cuit and recep_cuit != emisor:
        r.cuit_receptor = recep_cuit
    else:
        r.cuit_receptor = next((c for c in todos if c != emisor), None)

    # DNI del receptor (documento), típico en facturas B/C.
    dni_m = _DNI.search(text)
    if dni_m:
        r.dni_receptor = _norm_dni(dni_m.group(1))

    # Punto de venta + número de comprobante.
    pv = _PV_LABEL.search(text)
    comp = _COMP_LABEL.search(text)
    if pv:
        r.punto_venta = pv.group(1).zfill(5)
    if comp:
        r.numero_comprobante = comp.group(1).zfill(8)
    if not (r.punto_venta and r.numero_comprobante):
        combo = _PV_COMP_COMBO.search(text)
        if combo:
            r.punto_venta = r.punto_venta or combo.group(1).zfill(5)
            r.numero_comprobante = r.numero_comprobante or combo.group(2).zfill(8)

    # CAE: etiqueta ("CAE"/"C.A.E."/"Código de Autorización") + 14 dígitos; si no,
    # fallback a un número aislado de 14 dígitos.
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
    vto = _CAE_VTO.search(text)
    if vto:
        r.cae_vto = vto.group(1)

    # Importe total (con nivel de confianza).
    r.importe_total, imp_confiable = _find_importe(text)
    if r.importe_total and not imp_confiable:
        r.warnings.append(
            'No se encontró la etiqueta "Importe Total" con certeza; se tomó una '
            "estimación del total. Verificá el valor."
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
    """Pipeline completo: desbloquear → extraer texto → parsear campos."""
    desbloqueado = unlock_pdf(data, password=password)
    texto = extract_text(desbloqueado)
    return parse_factura(texto)
