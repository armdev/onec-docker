#!/usr/bin/env bash
# Waits until the services of the stack are healthy. The first start of 1C restores the
# infobase from base/, which takes minutes for 1C:Accounting, so the wait is long and shows
# the last line of the log meanwhile.
set -euo pipefail
cd "$(dirname "$0")/.."
# shellcheck source=scripts/common.sh
source scripts/common.sh

timeout=${WAIT_TIMEOUT:-900}
services=("$BACKEND_SERVICE" mcp)
if [[ ${OLLAMA_MODE:-docker} == docker ]]; then
    services+=(ollama)
fi

start=$SECONDS
for service in "${services[@]}"; do
    printf 'Waiting for %s ' "$service"
    last=""
    while true; do
        id=$(service_container "$service")
        state=$( [[ -n $id ]] && container_state "$id" || echo missing)
        case $state in
            running/healthy | running)
                echo " ${C_OK}ready${C_OFF}"
                break
                ;;
            exited* | dead* | missing)
                echo " ${C_FAIL}$state${C_OFF}"
                compose logs --tail=30 "$service" || true
                exit 1
                ;;
        esac
        if ((SECONDS - start > timeout)); then
            echo " ${C_FAIL}not ready after ${timeout}s ($state)${C_OFF}"
            compose logs --tail=30 "$service" || true
            exit 1
        fi
        line=$(docker logs --tail 1 "$id" 2>&1 | cut -c1-100)
        if [[ -n $line && $line != "$last" && $service == "$BACKEND_SERVICE" ]]; then
            printf '\n  %s%s%s ' "$C_DIM" "$line" "$C_OFF"
            last=$line
        else
            printf '.'
        fi
        sleep 2
    done
done
