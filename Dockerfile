ARG PYTHON_IMAGE=python:3.12-slim
FROM ${PYTHON_IMAGE}
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /srv/rag
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY src/kb ./src/kb
COPY config/pilot.yaml ./config/pilot.yaml
COPY config/chunking.yaml config/retrieval.yaml config/lexicon.txt ./config/
COPY db/init.sql ./db/init.sql
COPY scripts/smoke.py ./scripts/smoke.py
USER 65532:65532
CMD ["uvicorn", "app.api:app", "--host", "0.0.0.0", "--port", "8000"]
