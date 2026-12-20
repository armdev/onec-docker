# Helpers of the Makefile scripts. Sourced, not run.
# shellcheck shell=bash

ENV_FILE=${ENV_FILE:-.env}
COMPOSE_CMD=${COMPOSE_CMD:-docker compose}

if [[ -t 1 ]]; then
    C_OK=$'\033[32m' C_WARN=$'\033[33m' C_FAIL=$'\033[31m' C_DIM=$'\033[2m' C_BOLD=$'\033[1m' C_OFF=$'\033[0m'
else
    C_OK='' C_WARN='' C_FAIL='' C_DIM='' C_BOLD='' C_OFF=''
fi

failures=0
ok() { printf '  [%s ok %s] %s\n' "$C_OK" "$C_OFF" "$*"; }
warn() { printf '  [%swarn%s] %s\n' "$C_WARN" "$C_OFF" "$*"; }
fail() {
    printf '  [%sFAIL%s] %s\n' "$C_FAIL" "$C_OFF" "$*"
    failures=$((failures + 1))
}
hint() { printf '         %s%s%s\n' "$C_DIM" "$*" "$C_OFF"; }
title() { printf '\n%s%s%s\n' "$C_BOLD" "$*" "$C_OFF"; }

# env_value NAME [default]: the value from the environment, else from .env, else the default
env_value() {
    local name=$1 default=${2:-} value
    if [[ -n ${!name:-} ]]; then
        printf '%s' "${!name}"
        return
    fi
    if [[ -f $ENV_FILE ]]; then
        value=$(grep -E "^${name}=" "$ENV_FILE" | tail -n 1 | cut -d= -f2-)
        value=${value%\"}
        value=${value#\"}
        if [[ -n $value ]]; then
            printf '%s' "$value"
            return
        fi
    fi
    printf '%s' "$default"
}

compose() {
    # shellcheck disable=SC2086
    $COMPOSE_CMD "$@"
}

# service_container SERVICE: the id of the running container of the service, empty if none
service_container() {
    { COMPOSE_PROFILES='*' compose ps -q "$1" 2>/dev/null || true; } | head -n 1
}

# container_state ID: running/healthy, running/starting, exited, ...
container_state() {
    docker inspect -f '{{.State.Status}}{{if .State.Health}}/{{.State.Health.Status}}{{end}}' "$1" 2>/dev/null
}

port_busy() {
    (exec 3<>"/dev/tcp/127.0.0.1/$1") 2>/dev/null
}
