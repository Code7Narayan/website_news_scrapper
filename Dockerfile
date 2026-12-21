FROM python:3.11-slim-bookworm

# Chromium for Playwright lives outside the user's home directory
ENV PLAYWRIGHT_BROWSERS_PATH=/ms-playwright \
    DBUS_SESSION_BUS_ADDRESS=/dev/null \
    QT_X11_NO_MITSHM=1

# Set working directory
WORKDIR /app

# Install Node.js 22 LTS for the self-hosted WhatsApp Channel service
RUN apt-get update -y && apt-get install -y --no-install-recommends curl ca-certificates gnupg \
    && curl -fsSL https://deb.nodesource.com/setup_22.x | bash - \
    && apt-get install -y --no-install-recommends nodejs \
    && rm -rf /var/lib/apt/lists/*

# Copy Python requirements and install
COPY backend/requirements.txt .
RUN pip install --no-cache-dir -r requirements.txt \
    && python -m playwright install --with-deps chromium \
    && chmod -R a+rX /ms-playwright

# Copy and install WhatsApp Node.js service
COPY whatsapp-service/package*.json /app/whatsapp-service/
COPY whatsapp-service/patch-wwebjs.js /app/whatsapp-service/
RUN cd /app/whatsapp-service && npm install --omit=dev
COPY whatsapp-service/ /app/whatsapp-service/

# Copy and install dedicated Publisher Scraper Node.js service (reuses /ms-playwright Chromium)
COPY scraper-service/package*.json /app/scraper-service/
RUN cd /app/scraper-service && PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 npm install --omit=dev
COPY scraper-service/ /app/scraper-service/

# Copy application files
COPY backend/ /app/backend/
COPY frontend/ /app/frontend/
COPY deployment/ /app/deployment/

RUN mkdir -p /app/backend/app/logs /app/backend/app/storage/generated_images \
    /app/whatsapp-service/.wwebjs_auth /app/whatsapp-service/.wwebjs_cache

WORKDIR /app/backend

# Consistent with backend/.env.example and deployment/nginx/nse-automation.conf (override with -e PORT=...)
ENV PORT=8000
EXPOSE 8000

# Run the FastAPI application using run.py
CMD ["python", "run.py"]
