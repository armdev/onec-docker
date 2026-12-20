#!/usr/bin/env bash
# Builds the images of the stack that are not built yet, so 'make up' works from scratch.
set -euo pipefail
cd "$(dirname "$0")/.."
# shellcheck source=scripts/common.sh
source scripts/common.sh

namespace=$(env_value IMAGE_NAMESPACE onec-devops)
if [[ ${ONEC_BACKEND:-1c} == 1c ]]; then
    image="$namespace/1cv8-server:$(env_value ONEC_VERSION)"
    if ! docker image inspect "$image" >/dev/null 2>&1; then
        echo "Building $image, it takes several minutes..."
        compose build accounting
    fi
fi
# The AI image is cheap to rebuild and the cache keeps it current with the sources
compose build mcp
