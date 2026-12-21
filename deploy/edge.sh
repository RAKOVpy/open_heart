#!/bin/sh
set -eu
proxy=$1
fail() { echo "$*" >&2; exit 1; }
inside() { docker exec "$proxy" "$@"; }
# Контейнер может запускать общий конфиг, который импортирует основной Caddyfile.
args=$(docker inspect -f '{{range .Args}}{{println .}}{{end}}' "$proxy")
conf=$(printf '%s\n' "$args" | awk '
    $0 == "--config" { getline; print; exit }
    /^--config=/ { sub(/^--config=/, ""); print; exit }
')
case "$conf" in
    /etc/caddy/Caddyfile|/etc/caddy/edge/Caddyfile) ;;
    *) fail "Не удалось определить поддерживаемый --config Caddy. Конфигурация не изменена." ;;
esac
dir=$(docker inspect -f '{{range .Mounts}}{{if eq .Destination "/etc/caddy/edge"}}{{.Source}}{{end}}{{end}}' "$proxy")
[ -d "$dir" ] || fail "Не найден каталог /etc/caddy/edge."
docker inspect -f '{{json .NetworkSettings.Networks}}' "$proxy" | grep -q '"edge":' ||
    fail "Прокси не подключён к edge."
inside wget -qO- http://openheartekb-site:8080/api/status | grep -q '"open"' ||
    fail "Проверьте доступ к openheartekb-site:8080 из прокси и наличие wget."

config=$(inside cat "$conf")
pattern=$(printf '%s\n' "$config" | awk -v base="${conf%/*}" '
    $1=="import" {
        path = $2
        if (path !~ /^\//) path = base "/" path
        if (path ~ /^\/etc\/caddy\/edge\/(sites\/)?\*(\.[A-Za-z0-9_-]+)?$/) {
            print path
            exit
        }
    }
')
[ -n "$pattern" ] || fail "Не найден подходящий import в $conf. Конфигурация не изменена."
case "$pattern" in
    /etc/caddy/edge/sites/*) dir="$dir/sites" ;;
esac
[ -d "$dir" ] && [ ! -L "$dir" ] || fail "Проверьте каталог импорта Caddy."
file="$dir/openheartekb.ru${pattern##*\*}"
echo "Caddy: $conf, импорт: $pattern"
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
inside caddy adapt --config "$conf" --adapter caddyfile | grep -Fq 'openheartekb-site:8080' ||
    fail "Caddy не подключил файл домена."
inside caddy validate --config "$conf" --adapter caddyfile
inside caddy reload --config "$conf" --adapter caddyfile
created=no
echo "Конфигурация домена подключена: $file"
