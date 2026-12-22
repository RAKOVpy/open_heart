#!/bin/sh
set -eu
cd "$(dirname "$0")"
exec docker compose exec -T site python -m flask --app server excel "$@"
