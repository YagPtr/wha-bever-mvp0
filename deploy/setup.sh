#!/usr/bin/env bash
# Bootstrap VM для пилота WhA/Bever. Запускать один раз от root:
#   bash setup.sh <домен>          (например: bash setup.sh wha-pilot.duckdns.org)
# Ожидает, что код приложения уже лежит в /opt/wha (см. DEPLOY.md, шаг 3).

set -euo pipefail
DOMAIN="${1:?укажи домен, например: bash setup.sh wha-pilot.duckdns.org}"

echo "== 1/4: пакеты =="
apt-get update -qq
apt-get install -y -qq python3-venv nginx certbot python3-certbot-nginx >/dev/null

echo "== 2/4: приложение (/opt/wha) =="
cd /opt/wha
python3 -m venv .venv
.venv/bin/pip install -q -r requirements.txt

echo "== 3/4: systemd =="
if [ ! -f /etc/systemd/system/wha.service ]; then
    cp deploy/wha.service /etc/systemd/system/wha.service
    echo "!!! Открой /etc/systemd/system/wha.service и впиши ключи и WHA_BASE_URL=https://$DOMAIN"
    echo "!!! (генерация: python3 -c \"import secrets;print(secrets.token_urlsafe(16))\")"
    echo "!!! Потом: systemctl daemon-reload && systemctl enable --now wha"
else
    systemctl restart wha
fi

echo "== 4/4: nginx =="
sed "s/<ТВОЙ-ДОМЕН>/$DOMAIN/" deploy/nginx-wha.conf > /etc/nginx/sites-available/wha
ln -sf /etc/nginx/sites-available/wha /etc/nginx/sites-enabled/wha
rm -f /etc/nginx/sites-enabled/default
nginx -t && systemctl reload nginx

echo "== TLS =="
certbot --nginx -d "$DOMAIN" --non-interactive --agree-tos -m "admin@$DOMAIN" || \
    echo "!! certbot не прошёл (DNS ещё не прописан?) — повтори: certbot --nginx -d $DOMAIN"

echo "== Таймзона (границы дат) =="
timedatectl set-timezone Europe/Moscow

echo
echo "Готово. Проверка: curl -s https://$DOMAIN/start | head -1"
echo "Бэкап (в cron): 0 4 * * * sqlite3 /opt/wha/wha.db \"VACUUM INTO '/root/backup/wha-\$(date +\%F).db'\""
mkdir -p /root/backup
