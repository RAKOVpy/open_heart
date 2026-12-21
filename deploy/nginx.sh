#!/bin/sh
set -eu
PATH=/usr/sbin:/usr/bin:/sbin:/bin:/snap/bin
port=$1
case "$port" in ''|*[!0-9]*) exit 1 ;; esac
domain=openheartekb.ru
conf=/etc/nginx/conf.d/openheartekb.ru.conf
fail() { echo "$*" >&2; exit 1; }

systemctl is-active --quiet nginx || fail "Системный nginx не запущен."
listeners=$(ss -H -ltnp '( sport = :80 or sport = :443 )')
if printf '%s\n' "$listeners" | grep -v '"nginx"' | grep -q .; then
    fail "На 80 или 443 работает другой сервис. Настройки не изменены."
fi
config=$(nginx -T) || fail "Проверьте nginx -t"
if [ -e "$conf" ]; then
    grep -Fxq "# openheartekb $port" "$conf" || fail "Проверьте существующий $conf и порт."
    if grep -q 'ssl_certificate ' "$conf"; then
        echo "HTTPS уже настроен в $conf"
        exit 0
    fi
elif printf '%s\n' "$config" | grep -E '^[[:space:]]*server_name' | grep -Fq "$domain"; then
    fail "Домен уже настроен в Nginx. Используйте sh deploy.sh external."
else
    printf '%s\n' "$config" | grep -Eq '^[[:space:]]*include[[:space:]]+/etc/nginx/conf.d/\*\.conf;' ||
        fail "Nginx не подключает /etc/nginx/conf.d/*.conf."
fi

echo "Будет настроен отдельный хост $domain и запущен Certbot для Nginx."
if ! command -v certbot >/dev/null; then
    command -v apt-get >/dev/null || fail "Установите certbot с плагином nginx."
    apt-get update
    apt-get install certbot python3-certbot-nginx
fi
certbot plugins | grep -q 'nginx' || fail "Установите плагин nginx для Certbot."
if [ ! -e "$conf" ]; then
    # Создаём только свой файл. При неудачной проверке nginx не перезагружается.
    set -C
    cat > "$conf" <<EOF
# openheartekb $port
server {
    listen 80;
    server_name openheartekb.ru;
    location / {
        if (\$scheme = http) { return 503; }
        proxy_set_header Host \$host;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_pass http://127.0.0.1:$port;
    }
}
EOF
    set +C
    if ! nginx -t; then
        mv "$conf" "$conf.disabled.$$"
        exit 1
    fi
fi
nginx -t
systemctl reload nginx
certbot --nginx --redirect -d "$domain"
if systemctl cat certbot.timer >/dev/null 2>&1; then
    systemctl enable --now certbot.timer
fi
