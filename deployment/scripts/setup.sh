#!/usr/bin/env bash
# ============================================================
# News Automation — Ubuntu 22.04 VPS Setup Script
# Run as root or with sudo: bash setup.sh
# ============================================================

set -euo pipefail

APP_DIR="/var/www/nse-news-automation"
VENV_DIR="$APP_DIR/venv"
LOG_DIR="/var/log/nse-automation"
PYTHON="python3.11"

echo "▶ Updating system packages..."
apt-get update -y && apt-get upgrade -y

echo "▶ Installing system dependencies..."
apt-get install -y \
    python3.11 python3.11-venv python3.11-dev python3-pip \
    build-essential libmysqlclient-dev pkg-config \
    nginx supervisor curl git unzip

if ! command -v node >/dev/null 2>&1; then
    echo "▶ Installing Node.js 22 LTS for WhatsApp Channel service..."
    curl -fsSL https://deb.nodesource.com/setup_22.x | bash -
    apt-get install -y nodejs
fi

echo "▶ Creating directories..."
mkdir -p "$APP_DIR" "$LOG_DIR"
mkdir -p "$APP_DIR/backend/app/logs"
chown -R www-data:www-data "$APP_DIR" "$LOG_DIR"

echo "▶ Creating Python virtual environment..."
$PYTHON -m venv "$VENV_DIR"
source "$VENV_DIR/bin/activate"

echo "▶ Installing Python dependencies..."
pip install --upgrade pip wheel setuptools
pip install -r "$APP_DIR/backend/requirements.txt"

echo "▶ Installing headless Chromium for JavaScript-rendered news sites..."
export PLAYWRIGHT_BROWSERS_PATH="$APP_DIR/pw-browsers"
"$VENV_DIR/bin/python" -m playwright install --with-deps chromium

if [ -d "$APP_DIR/whatsapp-service" ]; then
    echo "▶ Installing WhatsApp Channel Node.js dependencies..."
    cd "$APP_DIR/whatsapp-service"
    npm install --omit=dev
    mkdir -p "$APP_DIR/whatsapp-service/.wwebjs_auth" "$APP_DIR/whatsapp-service/.wwebjs_cache"
    chown -R www-data:www-data "$APP_DIR/whatsapp-service"
fi

if [ -d "$APP_DIR/scraper-service" ]; then
    echo "▶ Installing Publisher Scraper Node.js dependencies..."
    cd "$APP_DIR/scraper-service"
    PLAYWRIGHT_SKIP_BROWSER_DOWNLOAD=1 npm install --omit=dev
    chown -R www-data:www-data "$APP_DIR/scraper-service"
fi

echo "▶ Configuring environment..."
if [ ! -f "$APP_DIR/backend/.env" ]; then
    cp "$APP_DIR/backend/.env.example" "$APP_DIR/backend/.env"
    echo "⚠  IMPORTANT: Edit $APP_DIR/backend/.env with your credentials!"
fi

echo "▶ Running database migration..."
cd "$APP_DIR/backend"
"$VENV_DIR/bin/python" run.py --init-db
"$VENV_DIR/bin/python" run.py --migrate

# the service runs as www-data and must be able to write logs and images
mkdir -p "$APP_DIR/backend/app/storage/generated_images"
chown -R www-data:www-data "$APP_DIR/backend/app/storage" "$APP_DIR/backend/app/logs" "$LOG_DIR"

echo "▶ Installing Supervisor config..."
cp "$APP_DIR/deployment/supervisor/nse-automation.conf" /etc/supervisor/conf.d/
mkdir -p /var/log/nse-automation
chown www-data:www-data /var/log/nse-automation
supervisorctl reread && supervisorctl update

echo "▶ Installing Nginx config..."
cp "$APP_DIR/deployment/nginx/nse-automation.conf" /etc/nginx/sites-available/
if [ ! -f /etc/nginx/sites-enabled/nse-automation ]; then
    ln -s /etc/nginx/sites-available/nse-automation /etc/nginx/sites-enabled/
fi
nginx -t && systemctl reload nginx

echo ""
echo "✅ News Automation setup complete!"
echo ""
echo "Next steps:"
echo "  1. Edit $APP_DIR/backend/.env with your DB and API credentials"
echo "  2. supervisorctl restart nse-automation"
echo "  3. Open http://your-server-ip/ in your browser"
echo "  4. Login with your existing admin/editor account"
echo "  5. API docs (debug mode): http://your-server-ip/api/docs"
