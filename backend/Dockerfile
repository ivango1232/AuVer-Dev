FROM node:24-alpine AS swagger-assets
WORKDIR /assets
COPY swagger-assets/package.json swagger-assets/package-lock.json ./
RUN npm ci --ignore-scripts --no-audit --no-fund

FROM python:3.13-slim

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1

WORKDIR /app
COPY requirements.txt ./
RUN pip install --no-cache-dir -r requirements.txt \
    && groupadd --system auver \
    && useradd --system --gid auver --no-create-home auver

COPY app ./app
COPY --from=swagger-assets /assets/node_modules/swagger-ui-dist/swagger-ui-bundle.js /assets/node_modules/swagger-ui-dist/swagger-ui.css /assets/node_modules/swagger-ui-dist/favicon-32x32.png ./app/static/swagger/
USER auver
EXPOSE 8000
CMD ["uvicorn", "app.main:app", "--host", "0.0.0.0", "--port", "8000", "--no-server-header"]
