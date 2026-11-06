# One image: the built web app served by the FastAPI backend on port 8080.

FROM node:22-slim AS web
WORKDIR /web
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim
WORKDIR /app
COPY backend/requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt
COPY backend/ ./
COPY --from=web /web/dist ./web
ENV UNDO_WEB_DIST=/app/web \
    UNDO_DB_PATH=/tmp/undo.db \
    PYTHONUNBUFFERED=1
EXPOSE 8080
CMD ["uvicorn", "undo.api:app", "--host", "0.0.0.0", "--port", "8080"]
