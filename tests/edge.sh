#!/bin/sh
# Проверка выбора конфигурации и отката без обращения к реальному Docker.
set -eu
tmp=$(mktemp -d)
trap 'rm -f "$tmp/docker" "$tmp/reload" "$tmp/edge/sites/openheartekb.ru.caddy" "$tmp/edge/openheartekb.ru.caddy"; rmdir "$tmp/edge/sites" "$tmp/edge" "$tmp"' EXIT
export tmp PATH="$tmp:$PATH"
mkdir -p "$tmp/edge/sites"
cat > "$tmp/docker" <<'END'
#!/bin/sh
case "$*" in
    *".Args"*) printf 'run\n--config\n%s\n--adapter\ncaddyfile\n' "$CONF" ;;
    *Mounts*) echo "$tmp/edge" ;;
    *Networks*) echo '{"edge":{}}' ;;
    *wget*) echo '{"open":true}' ;;
    *"cat $CONF") printf 'import /etc/caddy/Caddyfile\nimport %s\n' "$PATTERN" ;;
    *"adapt --config $CONF "*) cat "$FILE" ;;
    *"validate --config $CONF "*) exit "${FAIL:-0}" ;;
    *"reload --config $CONF "*) echo "$CONF" > "$tmp/reload" ;;
    *) exit 2 ;;
esac
END
chmod +x "$tmp/docker"
export CONF=/etc/caddy/edge/Caddyfile PATTERN='/etc/caddy/edge/sites/*.caddy'
export FILE="$tmp/edge/sites/openheartekb.ru.caddy"
if FAIL=1 sh deploy/edge.sh test; then exit 1; fi
test ! -f "$FILE"
test ! -f "$tmp/reload"
if PATTERN='/etc/caddy/other/*.caddy' sh deploy/edge.sh test; then exit 1; fi
test ! -f "$tmp/reload"
sh deploy/edge.sh test
test "$(cat "$tmp/reload")" = "$CONF"
grep -q openheartekb-site "$FILE"
PATTERN='sites/*.caddy' sh deploy/edge.sh test
echo other > "$FILE"
if sh deploy/edge.sh test; then exit 1; fi
test "$(cat "$FILE")" = other
export CONF=/etc/caddy/Caddyfile PATTERN='edge/*.caddy' FILE="$tmp/edge/openheartekb.ru.caddy"
sh deploy/edge.sh test
test "$(cat "$tmp/reload")" = "$CONF"
if CONF=/other sh deploy/edge.sh test; then exit 1; fi
echo OK
