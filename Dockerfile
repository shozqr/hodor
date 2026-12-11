# Hodor - FastAPI + OpenCV + MediaPipe
FROM python:3.12-slim

# OpenCV ve MediaPipe'ın ihtiyaç duyduğu sistem kütüphaneleri
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
        libgl1 libegl1 libgles2 libglib2.0-0 libxcb1 \
 && rm -rf /var/lib/apt/lists/*

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1 \
    PIP_DEFAULT_TIMEOUT=120 \
    PIP_RETRIES=10 \
    VIRTUAL_ENV=/opt/venv \
    PATH="/opt/venv/bin:$PATH"

# Ödev şartı: bağımlılıklar Python sanal ortamına (venv) kurulur
RUN python -m venv $VIRTUAL_ENV

WORKDIR /app
COPY requirements.txt .
RUN pip install -r requirements.txt

# Yapay zeka modelleri imaja gömülür (sınıfta internet olmasa da çalışır)
COPY scripts/download_models.py scripts/
RUN python scripts/download_models.py /app/models

COPY app ./app

ENV MODELS_DIR=/app/models
EXPOSE 8000
HEALTHCHECK --interval=15s --timeout=5s --start-period=40s \
  CMD python -c "import urllib.request,sys; sys.exit(0 if urllib.request.urlopen('http://127.0.0.1:8000/api/health', timeout=4).status == 200 else 1)"

CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000"]
