#!/usr/bin/env bash
# make env: creates .env from .env.example, writes the settings given as NAME=value and
# checks the setup. With --check it only checks and changes nothing.
set -euo pipefail
cd "$(dirname "$0")/.."
# shellcheck source=scripts/common.sh
source scripts/common.sh

check_only=false
if [[ ${1:-} == --check ]]; then
    check_only=true
    shift
fi

# set_setting NAME VALUE: replaces NAME=... or the commented "# NAME=..." line, or appends it
set_setting() {
    local name=$1 value=$2 tmp
    tmp=$(mktemp)
    awk -v name="$name" -v value="$value" '
        BEGIN { done = 0 }
        !done && ($0 ~ "^" name "=" || $0 ~ "^# *" name "=") { print name "=" value; done = 1; next }
        $0 ~ "^" name "=" { next }
        { print }
        END { if (!done) print name "=" value }
    ' "$ENV_FILE" >"$tmp"
    cat "$tmp" >"$ENV_FILE"
    rm -f "$tmp"
}

if [[ ! -f $ENV_FILE ]]; then
    if [[ $check_only == true ]]; then
        echo "No $ENV_FILE yet. Run 'make env' first (or 'make env ONEC_BACKEND=mock' to try without 1C)."
        exit 1
    fi
    cp .env.example "$ENV_FILE"
    echo "Created $ENV_FILE from .env.example"
fi

for setting in "$@"; do
    name=${setting%%=*}
    value=${setting#*=}
    set_setting "$name" "$value"
    echo "Set $name=$value in $ENV_FILE"
    export "$name=$value"
done

backend=$(env_value ONEC_BACKEND 1c)
ollama_mode=$(env_value OLLAMA_MODE docker)
model=$(env_value OLLAMA_MODEL qwen2.5:7b)
namespace=$(env_value IMAGE_NAMESPACE onec-devops)

title "Docker"
if ! command -v docker >/dev/null; then
    fail "docker is not installed: https://docs.docker.com/engine/install/"
elif ! docker info >/dev/null 2>&1; then
    fail "the Docker daemon is not reachable"
    hint "start it (sudo systemctl start docker) and add yourself to the docker group:"
    hint "sudo usermod -aG docker \$USER, then log in again"
else
    ok "Docker $(docker version -f '{{.Server.Version}}' 2>/dev/null)"
    compose_version=$(docker compose version --short 2>/dev/null || true)
    if [[ -z $compose_version ]]; then
        fail "the Docker Compose plugin is missing: install docker-compose-plugin"
    elif [[ $(printf '%s\n' 2.24.4 "${compose_version#v}" | sort -V | head -n 1) != 2.24.4 ]]; then
        fail "Docker Compose $compose_version is older than 2.24.4"
    else
        ok "Docker Compose $compose_version"
    fi
fi

title "1C backend: $backend"
case $backend in
    mock)
        ok "the mock of 1C:Accounting: no platform, license or infobase needed"
        ;;
    1c)
        version=$(env_value ONEC_VERSION)
        if [[ -z $version ]]; then
            fail "ONEC_VERSION is not set: make env ONEC_VERSION=8.3.27.2342"
        else
            image="$namespace/1cv8-server:$version"
            if docker image inspect "$image" >/dev/null 2>&1; then
                ok "image $image is built"
            else
                archive=$(env_value ONEC_ARCHIVE)
                found=""
                if [[ -n $archive ]]; then
                    [[ -f distr/$archive ]] && found=distr/$archive
                else
                    for ext in zip tar.gz; do
                        candidate="distr/server64_${version//./_}.$ext"
                        [[ -f $candidate ]] && found=$candidate
                    done
                fi
                if [[ -n $found ]]; then
                    ok "platform archive $found, 'make up' builds $image from it"
                else
                    fail "no platform archive for $version in distr/"
                    hint "download server64_${version//./_}.zip (or .tar.gz) for Linux x86_64 from"
                    hint "https://releases.1c.ru and put it into distr/, or try the stack on the mock:"
                    hint "make env ONEC_BACKEND=mock"
                fi
            fi
        fi
        infobase=$(env_value ACCOUNTING_INFOBASE)
        volume_exists=false
        if docker volume inspect onec_accounting-data >/dev/null 2>&1; then
            volume_exists=true
        fi
        if [[ -n $infobase ]]; then
            if [[ -f base/$infobase ]]; then
                ok "infobase source base/$infobase ($(du -h "base/$infobase" | cut -f1))"
            elif [[ $volume_exists == true ]]; then
                ok "the infobase is already in the volume accounting-data (base/$infobase is not needed)"
            else
                fail "no file base/$infobase"
                hint "put the 1C:Accounting dump (.dt), infobase (1Cv8.1CD) or configuration (.cf)"
                hint "into base/ and set its name: make env ACCOUNTING_INFOBASE=accounting.dt"
            fi
        elif [[ $volume_exists == true ]]; then
            ok "the infobase is in the volume accounting-data"
        else
            warn "ACCOUNTING_INFOBASE is not set: an EMPTY infobase will be created"
            hint "for 1C:Accounting put its dump (.dt) into base/ and run"
            hint "make env ACCOUNTING_INFOBASE=accounting.dt"
        fi
        ;;
    *)
        fail "ONEC_BACKEND must be 1c or mock, not '$backend'"
        ;;
esac

title "Ollama: $ollama_mode, model $model"
case $ollama_mode in
    docker)
        ok "Ollama runs in a container, 'make up' pulls the model"
        if [[ $(env_value OLLAMA_GPU none) == nvidia ]]; then
            if docker info 2>/dev/null | grep -qi nvidia; then
                ok "NVIDIA runtime is available"
            else
                fail "OLLAMA_GPU=nvidia, but Docker has no NVIDIA runtime"
                hint "install the NVIDIA Container Toolkit or set OLLAMA_GPU=none"
            fi
        else
            hint "the model runs on the CPU; with an NVIDIA GPU set OLLAMA_GPU=nvidia"
        fi
        ;;
    host)
        if tags=$(curl -fsS --max-time 3 http://127.0.0.1:11434/api/tags 2>/dev/null); then
            if grep -q "\"name\":\"${model}\"" <<<"$tags" \
                || grep -q "\"name\":\"${model}:latest\"" <<<"$tags"; then
                ok "the Ollama of this machine has $model"
            else
                warn "the Ollama of this machine has no $model: ollama pull $model"
            fi
            hint "containers reach it at host.docker.internal: it must listen on all addresses,"
            hint "e.g. sudo systemctl edit ollama -> Environment=\"OLLAMA_HOST=0.0.0.0\""
        else
            fail "no Ollama answers on http://127.0.0.1:11434"
            hint "install it from https://ollama.com/download or use OLLAMA_MODE=docker"
        fi
        ;;
    *)
        fail "OLLAMA_MODE must be docker or host, not '$ollama_mode'"
        ;;
esac
if command -v free >/dev/null; then
    memory=$(free -g | awk '/^Mem:/ {print $2}')
    if [[ $memory -lt 8 ]]; then
        warn "${memory} GB of RAM: a 7B model needs about 6 GB, try OLLAMA_MODEL=qwen2.5:3b"
    fi
fi

title "Ports"
running=$(COMPOSE_PROFILES='*' compose ps --status running -q 2>/dev/null | wc -l)
for spec in "ACCOUNTING_PORT:8314:1C web client and OData" "MCP_PORT:8000:MCP server" \
    "OLLAMA_PORT:11434:Ollama"; do
    IFS=: read -r name default what <<<"$spec"
    port=$(env_value "$name" "$default")
    if [[ $name == OLLAMA_PORT && $ollama_mode != docker ]]; then
        continue
    fi
    if port_busy "$port" && [[ $running -eq 0 ]]; then
        warn "port $port ($what) is taken, set another one: make env $name=<port>"
    else
        ok "port $port: $what"
    fi
done

echo
if [[ $failures -gt 0 ]]; then
    echo "${C_FAIL}$failures problem(s) to fix before 'make up'.${C_OFF}"
    if [[ $backend == 1c ]]; then
        echo "No 1C distribution at hand? Try the whole stack on the mock of 1C:Accounting:"
        echo "  make env ONEC_BACKEND=mock && make up"
    fi
    # make env only reports them, make check (run by make up) stops on them
    [[ $check_only == true ]] && exit 1
    exit 0
fi
if [[ $check_only == false ]]; then
    echo "${C_OK}Ready.${C_OFF} Next: make up"
fi
