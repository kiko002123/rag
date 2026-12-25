FROM node:24-slim AS web
WORKDIR /ui
COPY frontend/package*.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build
FROM python:3.12-slim
WORKDIR /site
RUN apt-get update && apt-get install -y --no-install-recommends tesseract-ocr tesseract-ocr-eng tesseract-ocr-chi-sim && rm -rf /var/lib/apt/lists/*
COPY requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt PyYAML==6.0.4 'psycopg[binary]==3.3.9'
COPY scripts/scan_repository.py scripts/scan_repository.py
COPY app app
COPY src/kb src/kb
COPY config config
COPY db/init.sql db/init.sql
COPY tools/diagnose tools/diagnose
COPY --from=web /ui/dist frontend/dist
ENTRYPOINT ["python"]
