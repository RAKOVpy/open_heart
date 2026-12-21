#!/bin/sh
set -eu
proxy=$1
fail() { echo "$*" >&2; exit 1; }
inside() { docker exec "$proxy" "$@"; }
conf=/etc/caddy/Caddyfile
dir=$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/etc/caddy/edge"}}{{.Source}}{{end}}{{end}}' "$proxy")
[ -d "$dir" ] || fail "Не найден каталог /etc/caddy/edge."
docker inspect -f '{{json .NetworkSettings.Networks}}' "$proxy" | grep -q '"edge":' ||
    fail "Прокси не подключён к edge."
inside wget -qO- http://openheartekb-site:8080/api/status | grep -q '"open"' ||
    fail "Проверьте доступ к openheartekb-site:8080 из прокси и наличие wget."

pattern=$(inside cat "$conf" | awk '$1=="import" && $2 ~ /^(\/etc\/caddy\/)?edge\/\*(\.[A-Za-z0-9_-]+)?$/ {print $2; exit}')
if [ -z "$pattern" ]; then
    echo "Не найден подходящий import в $conf. Доступные правила:"
    inside cat "$conf" | awk '$1=="import" {print $1, $2}'
    exit 1
fi
file="$dir/openheartekb.ru${pattern##*\*}"
block='openheartekb.ru {
    encode zstd gzip
    reverse_proxy openheartekb-site:8080
}'
created=no
cleanup() {
    if [ "$created" = yes ] && [ "$(cat "$file")" = "$block" ]; then
        rm -- "$file"
    fi
}
trap cleanup EXIT
if [ -e "$file" ]; then
    [ "$(cat "$file")" = "$block" ] || fail "Уже существует другой конфиг $file."
else
    (set -C; umask 022; printf '%s\n' "$block" > "$file")
    created=yes
fi
inside caddy adapt --config "$conf" | grep -Fq 'openheartekb-site:8080' ||
    fail "Caddy не подключил файл домена."
inside caddy validate --config "$conf"
inside caddy reload --config "$conf"
created=no
echo "Конфигурация домена подключена: $file"
