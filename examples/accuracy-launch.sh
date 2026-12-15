#!/usr/bin/env bash
# Launch the external accuracy smoke harness against a Kimi K3.1-Pro endpoint.
#
# This repository does not score accuracy. The kimi-cli / harbor
# tests_ai/accuracy_smoke suite lives outside the checkout and owns the tasks,
# the agent and the reward computation; this script only binds the same
# secret-safe service-access contract the capability harness uses to the
# environment variables that suite reads.
#
# Usage:
#   examples/accuracy-launch.sh <service-access.json> <path-to-run_smoke_vendor.sh>
#
# The API key is never an argument and is never written anywhere: it is read
# from the environment variable named by the access file's api_key_env.

set -euo pipefail

if [ "$#" -ne 2 ]; then
    echo "usage: $0 <service-access.json> <path-to-run_smoke_vendor.sh>" >&2
    exit 2
fi

access=$1
harness=$2

[ -r "$access" ] || { echo "unreadable access file: $access" >&2; exit 2; }
[ -x "$harness" ] || { echo "unrunnable harness: $harness" >&2; exit 2; }

# Emit shell-quoted assignments instead of parsing JSON in bash.
bindings=$(python3 - "$access" <<'PY'
import json, shlex, sys
value = json.load(open(sys.argv[1]))
for key, field in (("KVH_BASE_URL", "base_url"), ("KVH_SERVED_MODEL", "served_model"),
                   ("KVH_KEY_ENV", "api_key_env")):
    print(f"{key}={shlex.quote(str(value.get(field, '')))}")
PY
)
eval "$bindings"

for name in KVH_BASE_URL KVH_SERVED_MODEL KVH_KEY_ENV; do
    if [ -z "${!name}" ]; then
        echo "service access is missing a required field for $name" >&2
        exit 2
    fi
done

# Indirection keeps the key out of argv and out of this file.
api_key=${!KVH_KEY_ENV:-}
if [ -z "$api_key" ]; then
    echo "set $KVH_KEY_ENV in the current shell before launching" >&2
    exit 2
fi

# The suite builds harbor model ids as "<provider>/<model>".
export KIMI_VENDOR_BASE_URL="$KVH_BASE_URL"
export KIMI_VENDOR_API_KEY="$api_key"
export HARBOR_MODEL="kimi/$KVH_SERVED_MODEL"

# K3.1 preserve-thinking: kimi-cli only sends thinking={type:enabled,keep:all}
# when the model advertises a thinking capability and KIMI_MODEL_THINKING_KEEP
# is set. Both are forwarded into the task container by the vendor agent.
export KIMI_MODEL_CAPABILITIES="${KIMI_MODEL_CAPABILITIES:-thinking}"
export KIMI_MODEL_THINKING_KEEP="${KIMI_MODEL_THINKING_KEEP:-all}"

echo "accuracy target: $HARBOR_MODEL at $KIMI_VENDOR_BASE_URL" >&2
echo "accuracy suite: $harness (rewards are that suite's, not this repository's)" >&2

exec "$harness"
