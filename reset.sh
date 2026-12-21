#!/bin/sh
set -eu
cd "$(dirname "$0")"
# Работаем в запущенном контейнере с тем же томом и настройками, что и сайт.
exec docker compose exec -T site python reset.py
