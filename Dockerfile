# One image: the built web app served by the API on port 8080.
# Run "worker" as the command for the background worker, or any other command as a one-off.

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
RUN chmod +x docker-entrypoint.sh && useradd --create-home undo
USER undo
ENV UNDO_WEB_DIST=/app/web \
    PYTHONUNBUFFERED=1
EXPOSE 8080
ENTRYPOINT ["./docker-entrypoint.sh"]
