#!/usr/bin/env bash
# Stats Hub installer for a Debian/Ubuntu container (run as root, inside the CT).
# Usage: bash install.sh
set -euo pipefail

APP_DIR=/opt/stats-hub
WEB_DIR=/var/www/stats-hub
SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"

if [ "$(id -u)" -ne 0 ]; then
  echo "Run as root." >&2
  exit 1
fi

echo "==> Installing packages"
apt-get update -qq
apt-get install -y -qq python3 nginx cron curl

echo "==> Copying files to $APP_DIR"
mkdir -p "$APP_DIR/data" "$WEB_DIR"
if [ "$SRC_DIR" != "$APP_DIR" ]; then
  cp "$SRC_DIR"/collect.py "$SRC_DIR"/build_dashboard.py "$SRC_DIR"/manual.py "$SRC_DIR"/refresh_server.py \
     "$SRC_DIR"/template.html "$SRC_DIR"/config.json.example "$SRC_DIR"/README.md "$APP_DIR"/
fi
chmod +x "$APP_DIR"/collect.py "$APP_DIR"/manual.py "$APP_DIR"/refresh_server.py

if [ ! -f "$APP_DIR/config.json" ]; then
  cp "$APP_DIR/config.json.example" "$APP_DIR/config.json"
  echo "==> Created $APP_DIR/config.json (edit it and add your GitHub token)"
fi
chmod 600 "$APP_DIR/config.json"   # it contains the token

echo "==> nginx site on port 80"
cat > /etc/nginx/sites-available/stats-hub <<EOF
server {
    listen 80 default_server;
    listen [::]:80 default_server;
    root $WEB_DIR;
    index index.html;
    location = /refresh {
        proxy_pass http://127.0.0.1:8098/refresh;
        proxy_read_timeout 50s;
    }
    location / {
        try_files \$uri \$uri/ =404;
        add_header Cache-Control "no-cache";
    }
}
EOF
ln -sf /etc/nginx/sites-available/stats-hub /etc/nginx/sites-enabled/stats-hub
rm -f /etc/nginx/sites-enabled/default
nginx -t
systemctl enable --now nginx
systemctl reload nginx

echo "==> refresh service (lets the dashboard trigger a measurement on page load)"
cat > /etc/systemd/system/stats-hub-refresh.service <<EOF
[Unit]
Description=Stats Hub refresh trigger
After=network.target

[Service]
ExecStart=/usr/bin/python3 $APP_DIR/refresh_server.py
Restart=always
RestartSec=2
User=root

[Install]
WantedBy=multi-user.target
EOF
systemctl daemon-reload
systemctl enable --now stats-hub-refresh

echo "==> Daily cron job (06:15 local time)"
cat > /etc/cron.d/stats-hub <<EOF
15 6 * * * root /usr/bin/python3 $APP_DIR/collect.py >> /var/log/stats-hub.log 2>&1
EOF
chmod 644 /etc/cron.d/stats-hub
cat > /etc/logrotate.d/stats-hub <<EOF
/var/log/stats-hub.log {
    monthly
    rotate 6
    compress
    missingok
    notifempty
}
EOF
systemctl enable --now cron

echo "==> First run"
python3 "$APP_DIR/collect.py" || true

IP="$(hostname -I | awk '{print $1}')"
echo
echo "Done. Dashboard: http://$IP/"
echo "Next: put your GitHub token in $APP_DIR/config.json, then run:"
echo "  python3 $APP_DIR/collect.py"
