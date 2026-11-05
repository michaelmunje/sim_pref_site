# Multi-stage build: Node builds the SPA, Python serves API + SPA + media.
FROM node:20-bookworm-slim AS web
WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
RUN npm run build

FROM python:3.12-slim
RUN apt-get update && apt-get install -y --no-install-recommends ffmpeg && rm -rf /var/lib/apt/lists/*
WORKDIR /app
COPY backend/requirements.txt backend/requirements.txt
RUN pip install --no-cache-dir -r backend/requirements.txt "psycopg[binary]>=3.1"
COPY . .
COPY --from=web /src/frontend/dist /app/frontend/dist
ENV PREFSTUDY_FRONTEND_DIST=/app/frontend/dist
EXPOSE 8000
WORKDIR /app/backend
CMD ["python", "-m", "uvicorn", "app.main:get_app", "--factory", "--host", "0.0.0.0", "--port", "8000"]
