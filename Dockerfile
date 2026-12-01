ARG PYTHON_IMAGE=python:3.12-slim
FROM ${PYTHON_IMAGE} AS runtime
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /srv/rag
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY src/kb ./src/kb
COPY config/pilot.yaml ./config/pilot.yaml
COPY config/chunking.yaml config/retrieval.yaml config/lexicon.txt ./config/
COPY db/init.sql ./db/init.sql
COPY scripts/smoke.py scripts/auto_sync.py scripts/knowledge_gap_report.py ./scripts/
RUN install -d -m 0700 -o 65532 -g 65532 /var/lib/rag
USER 65532:65532
CMD ["uvicorn", "app.api:app", "--host", "0.0.0.0", "--port", "8000"]

FROM runtime AS with-ocr
USER root
RUN apt-get update \
    && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng tesseract-ocr-chi-sim \
    && rm -rf /var/lib/apt/lists/*
USER 65532:65532

FROM runtime AS app
