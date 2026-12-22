#!/bin/sh
set -eu
cd "$(dirname "$0")"
domain=openheartekb.ru
fail() { echo "$*" >&2; exit 1; }

docker compose version >/dev/null
docker info >/dev/null
if [ ! -f .env ]; then
    (umask 077; cp .env.example .env)
fi

# На обновлениях действующий прокси и его сертификаты не перенастраиваются.
update() {
    if [ "$1" = edge ]; then
        # При первой установке имя передано явно. На старых установках
        # post-merge знает только режим, поэтому ищем единственный HTTPS-прокси.
        if [ -n "${2:-}" ]; then
            export TRUSTED_PROXY="$2"
        elif [ -z "${TRUSTED_PROXY:-}" ] && ! grep -q '^TRUSTED_PROXY=' .env; then
            proxies=$(docker ps --filter network=edge --filter publish=443/tcp --format '{{.Names}}')
            if [ "$(printf '%s\n' "$proxies" | grep -c .)" = 1 ] &&
                docker inspect -f '{{range .Mounts}}{{println .Destination}}{{end}}' "$proxies" |
                    grep -qx '/etc/caddy/edge'; then
                export TRUSTED_PROXY="$proxies"
            else
                echo "Не удалось однозначно определить Caddy. Укажите TRUSTED_PROXY в .env для Excel." >&2
            fi
        fi
        docker compose -f compose.yaml -f compose.edge.yaml up -d --build --wait site
        return
    fi
    docker compose up -d --build --wait site
    if [ "$1" = caddy ]; then
        docker compose --profile https up -d --wait caddy
        docker compose --profile https exec -T caddy caddy reload --config /etc/caddy/Caddyfile
    fi
}

if [ "${1:-}" = update ]; then
    update "$2"
    exit
fi

if [ -d .git ]; then
    [ "$(git branch --show-current)" = main ] || fail "Устанавливайте из ветки main."
    if git config --get core.hooksPath >/dev/null; then
        fail "Уже настроен core.hooksPath. Существующие хуки оставлены без изменений."
    fi
    hook=.git/hooks/post-merge
    if [ -e "$hook" ] && ! grep -qx '# openheartekb deploy' "$hook"; then
        fail "Уже есть $hook. Существующий хук сохранён."
    fi
fi

mode=${1:-auto}
if [ "$mode" = auto ]; then
    if [ -n "$(docker compose --profile https ps -q caddy)" ]; then
        mode=caddy
    else
        command -v ss >/dev/null || fail "Для проверки портов нужен ss (iproute2)."
        listeners=$(ss -H -ltnp '( sport = :80 or sport = :443 )')
        if [ -z "$listeners" ]; then
            mode=caddy
        elif systemctl is-active --quiet nginx; then
            mode=nginx
        else
            echo "$listeners"
            docker ps --format '{{.Names}} {{.Ports}}'
            fail "Порты заняты. См. раздел «Другой прокси» в README.md."
        fi
    fi
fi
case "$mode" in
    edge) [ -n "${2:-}" ] || fail "Укажите контейнер: sh deploy.sh edge ИМЯ" ;;
    caddy|nginx|external) ;;
    *) fail "Режимы: auto, caddy, nginx, edge, external" ;;
esac
update "$mode" "${2:-}"
if [ "$mode" = edge ]; then
    sh deploy/edge.sh "$2"
fi

if [ "$mode" = nginx ]; then
    port=$(docker compose port site 8080 | sed 's/.*://')
    if [ "$(id -u)" = 0 ]; then
        sh deploy/nginx.sh "$port"
    else
        sudo sh deploy/nginx.sh "$port"
    fi
fi

if [ -d .git ]; then
    mkdir -p .git/hooks
    cat > "$hook" <<'HOOK'
#!/bin/sh
# openheartekb deploy
set -eu
[ "$(git branch --show-current)" = main ] || exit 0
[ "$(git rev-parse HEAD)" = "$(git rev-parse origin/main)" ] || exit 0
sh deploy.sh update "$(git config --local openheart.proxy)" || {
    echo 'ОШИБКА обновления контейнеров. Повторите sh deploy.sh' >&2
    exit 1
}
HOOK
    chmod 755 "$hook"
    git config --local openheart.proxy "$mode"
    git config --local pull.ff only
    git config --local pull.rebase false
    echo "Автообновление после git pull включено для main."
fi
echo "Режим $mode. Локальный адрес $(docker compose port site 8080)"
if [ "$mode" != external ]; then
    echo "После выпуска сертификата проверьте https://$domain/"
fi
