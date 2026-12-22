#!/bin/sh
# Проверить путь обновления post-merge для сервера, на котором уже работает edge.
set -eu
tmp=$(mktemp -d)
trap 'rm -f "$tmp/docker" "$tmp/deploy.sh" "$tmp/.env"; rmdir "$tmp"' EXIT
cp deploy.sh "$tmp/"
export PATH="$tmp:$PATH"
unset TRUSTED_PROXY
cat > "$tmp/docker" <<'END'
#!/bin/sh
case "$*" in
    'compose version'|info) ;;
    'ps --filter network=edge --filter publish=443/tcp --format {{.Names}}') printf '%s\n' "$PROXIES" ;;
    'inspect -f '*" front-1") echo "$MOUNT" ;;
    'compose -f compose.yaml -f compose.edge.yaml up -d --build --wait site')
        test "${TRUSTED_PROXY:-}" = "$EXPECTED" ;;
    *) exit 2 ;;
esac
END
chmod +x "$tmp/docker"
echo 'REGISTRATION_OPEN=true' > "$tmp/.env"
export PROXIES=front-1 MOUNT=/etc/caddy/edge
EXPECTED=front-1 sh "$tmp/deploy.sh" update edge
EXPECTED='' MOUNT=/other sh "$tmp/deploy.sh" update edge
EXPECTED='' PROXIES='front-1
front-2' sh "$tmp/deploy.sh" update edge
echo 'TRUSTED_PROXY=manual' >> "$tmp/.env"
EXPECTED='' sh "$tmp/deploy.sh" update edge
echo OK
