#!/bin/sh
set -eu
project=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)
umask 077
state="$project/state"
mkdir -p "$state/n8n"
node="$project/runtime/node24/bin/node"
app="$project/runtime-pnpm/node_modules/n8n/bin/n8n"
if [ ! -f "$app" ]; then
    app="$project/runtime/node_modules/n8n/bin/n8n"
fi
if [ ! -x "$node" ] && [ -x "$project/runtime/node_modules/node/bin/node" ]; then
    node="$project/runtime/node_modules/node/bin/node"
fi
test -x "$node"
test -f "$app"
if [ ! -s "$state/owner-password" ]; then
    python3 -c 'import secrets; print("Aa1!" + secrets.token_urlsafe(30))' > "$state/owner-password"
fi
if [ ! -s "$state/owner-bcrypt" ]; then
    /usr/sbin/htpasswd -niB local < "$state/owner-password" | cut -d: -f2 | sed 's/^\$2y\$/\$2b\$/' > "$state/owner-bcrypt"
fi
test -s "$state/owner-bcrypt"
export PATH="$(dirname -- "$node"):$PATH"
export N8N_PORT=5678 N8N_HOST=127.0.0.1 N8N_LISTEN_ADDRESS=127.0.0.1
export N8N_USER_FOLDER="$state/n8n"
export N8N_EDITOR_BASE_URL=http://127.0.0.1:5678/ WEBHOOK_URL=http://127.0.0.1:5678/
export N8N_INSTANCE_OWNER_MANAGED_BY_ENV=true
export N8N_INSTANCE_OWNER_EMAIL=operator@paper-repro.example
export N8N_INSTANCE_OWNER_FIRST_NAME=Paper N8N_INSTANCE_OWNER_LAST_NAME=Reproduction
export N8N_INSTANCE_OWNER_PASSWORD_HASH="$(cat "$state/owner-bcrypt")"
export N8N_DIAGNOSTICS_ENABLED=false N8N_VERSION_NOTIFICATIONS_ENABLED=false N8N_TEMPLATES_ENABLED=false
export N8N_COMMUNITY_PACKAGES_ENABLED=false N8N_BLOCK_ENV_ACCESS_IN_NODE=true
export N8N_RUNNERS_ENABLED=true N8N_RUNNERS_MODE=internal
export N8N_SSRF_PROTECTION_ENABLED=true N8N_SSRF_ALLOWED_IP_RANGES=127.0.0.1/32
export EXECUTIONS_TIMEOUT_MAX=3600
if [ "$(uname -s)" = Darwin ] && [ -x /usr/bin/sandbox-exec ]; then
    profile="$state/n8n-demo.sb"
    USER_HOME=$(dirname -- "$(dirname -- "$project")")
    USER_HOME=$(dirname -- "$USER_HOME")
    cat > "$profile" <<EOF
(version 1)
(allow default)
(deny file-read-data
  (require-all (subpath "$USER_HOME") (require-not (subpath "$project"))))
(deny file-write*
  (require-all (require-not (subpath "$state")) (require-not (literal "/dev/null"))))
(deny process-exec (require-not (literal "$node")))
(deny network*)
(allow network* (local ip "localhost:5678") (remote ip "localhost:5678")
  (local ip "localhost:5679") (remote ip "localhost:5679")
  (remote ip "localhost:5689") (local unix-socket))
EOF
    mkdir -p "$state/tmp"
    export TMPDIR="$state/tmp"
    exec /usr/bin/sandbox-exec -f "$profile" "$node" "$app" "$@"
fi
exec "$node" "$app" "$@"
