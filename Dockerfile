# Facturas — API FastAPI para desbloquear PDFs y extraer datos de facturas AFIP.
# pikepdf (qpdf) y pymupdf publican wheels manylinux, así que no hacen falta
# dependencias de sistema: la imagen slim + pip alcanza.
FROM python:3.12-slim AS runtime

WORKDIR /app
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PORT=8000

COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt

COPY app ./app

EXPOSE 8000
CMD ["sh", "-c", "uvicorn app.main:app --host 0.0.0.0 --port ${PORT:-8000}"]
