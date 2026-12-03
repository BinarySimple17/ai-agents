#!/bin/sh
# Рендер envoy.yaml из окружения (S54/feat-031): issuer/audience/имя cookie — один
# источник истины с auth и agent-api (те же AUTH_* в compose). Envoy не умеет
# подстановку env сам, envsubst в образе нет — точечный sed по трём плейсхолдерам.
# Пути и режим «только рендер» переопределяемы — для теста скрипта без запуска Envoy.
set -eu

template="${ENVOY_TEMPLATE_PATH:-/etc/envoy/envoy.yaml}"
rendered="${ENVOY_RENDERED_PATH:-/tmp/envoy.yaml}"

for name in AUTH_JWT_ISSUER AUTH_JWT_AUDIENCE AUTH_COOKIE_NAME; do
    value=$(printenv "$name" 2>/dev/null || true)
    case "$value" in
        '' | *[!A-Za-z0-9._:/-]*)
            echo "gateway: $name пуст или содержит недопустимые символы" >&2
            exit 1
            ;;
    esac
done

sed \
    -e "s|\${AUTH_JWT_ISSUER}|$AUTH_JWT_ISSUER|g" \
    -e "s|\${AUTH_JWT_AUDIENCE}|$AUTH_JWT_AUDIENCE|g" \
    -e "s|\${AUTH_COOKIE_NAME}|$AUTH_COOKIE_NAME|g" \
    "$template" >"$rendered"

if [ "${ENVOY_RENDER_ONLY:-0}" = "1" ]; then
    exit 0
fi
exec envoy -c "$rendered" "$@"
