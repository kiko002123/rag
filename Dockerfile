ARG PYTHON_IMAGE=python:3.12-slim
FROM ${PYTHON_IMAGE}
ENV PYTHONUNBUFFERED=1 PYTHONDONTWRITEBYTECODE=1
WORKDIR /srv/rag
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY app ./app
COPY scripts/smoke.py ./scripts/smoke.py
USER 65532:65532
CMD ["uvicorn", "app.api:app", "--host", "0.0.0.0", "--port", "8000"]
