#!/usr/bin/env bash
# Runs ON the VM as root (deploy.sh copies the code over and calls it). Safe to run again.
#
#   vm-setup.sh <private-ip> <gemini-key-secret> <database-url-secret> <fix-token-secret>
#
# Result: /opt/copilot (code, the demo in opentelemetry-demo/, .venv), owned by the user "copilot";
# the demo, kb-postgres and copilot-jaeger as containers; the detector and the fix service as
# systemd services. The agents themselves run on Cloud Run.
set -euo pipefail
VM_IP="$1" KEY_SECRET="$2" DB_SECRET="$3" FIX_SECRET="$4"
SRC="$(cd "$(dirname "$0")/../.." && pwd)"
APP=/opt/copilot
DEMO_TAG=3.1.0
export DEBIAN_FRONTEND=noninteractive

echo "--> packages"
if ! command -v docker >/dev/null; then
  apt-get update -q
  apt-get install -yq ca-certificates curl git make rsync python3-venv
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] \
https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
    > /etc/apt/sources.list.d/docker.list
  apt-get update -q
  apt-get install -yq docker-ce docker-ce-cli containerd.io docker-compose-plugin
fi
echo 'vm.max_map_count=262144' > /etc/sysctl.d/90-opensearch.conf && sysctl -q --system

echo "--> code"
id copilot >/dev/null 2>&1 || useradd --system --create-home --shell /bin/bash copilot
usermod -aG docker copilot          # restart_service calls the docker CLI
mkdir -p "$APP"
rsync -a --delete --exclude /opentelemetry-demo --exclude /.venv --exclude /runs --exclude '*.egg-info' "$SRC/" "$APP/"
chown copilot:copilot "$APP"
[[ -d "$APP/opentelemetry-demo" ]] || {
  git clone -q --depth 1 --branch "$DEMO_TAG" https://github.com/open-telemetry/opentelemetry-demo.git "$APP/opentelemetry-demo"
  git -C "$APP/opentelemetry-demo" apply "$APP/deploy/gcp/demo-local-changes.patch"
}
chown -R copilot:copilot "$APP"
as_copilot() { sudo -u copilot -H bash -c "cd $APP && $1"; }
as_copilot "test -d .venv || python3 -m venv .venv; .venv/bin/pip install -q -e . -c service/constraints.txt"

echo "--> settings and secret"
mkdir -p /etc/copilot
[[ -f /etc/copilot/settings.env ]] || cat > /etc/copilot/settings.env <<'ENV'
COPILOT_MODEL=gemini-3.5-flash-lite
COPILOT_LLM_RPM=8
COPILOT_OTLP_ENDPOINT=http://localhost:4328/v1/traces
DETECTOR_ARGS=--cooldown 3600
ENV
cat > /usr/local/sbin/copilot-fetch-secret <<FETCH
#!/usr/bin/env bash
# Secret Manager -> /run/copilot/secret.env (memory only, gone when the VM stops).
set -euo pipefail
MD=http://metadata.google.internal/computeMetadata/v1
H="Metadata-Flavor: Google"
PROJECT="\$(curl -fsS -H "\$H" \$MD/project/project-id)"
TOKEN="\$(curl -fsS -H "\$H" \$MD/instance/service-accounts/default/token | python3 -c 'import json,sys; print(json.load(sys.stdin)["access_token"])')"
read_secret() {
  curl -fsS -H @- "https://secretmanager.googleapis.com/v1/projects/\$PROJECT/secrets/\$1/versions/latest:access" <<<"Authorization: Bearer \$TOKEN" |
    python3 -c 'import base64,json,sys; print(base64.b64decode(json.load(sys.stdin)["payload"]["data"]).decode().strip())'
}
KEY="\$(read_secret $KEY_SECRET)"
DB_URL="\$(read_secret $DB_SECRET)"
FIX="\$(read_secret $FIX_SECRET)"
DB_PASSWORD="\${DB_URL#*://*:}"          # postgresql://copilot:<password>@host:port/copilot
install -d -m 0750 -g copilot /run/copilot
umask 027
cat > /run/copilot/secret.env <<ENV
GOOGLE_API_KEY=\$KEY
KB_DATABASE_URL=\$DB_URL
KB_POSTGRES_PASSWORD=\${DB_PASSWORD%%@*}
COPILOT_FIX_TOKEN=\$FIX
ENV
chgrp copilot /run/copilot/secret.env
FETCH
chmod 0755 /usr/local/sbin/copilot-fetch-secret

cat > /etc/systemd/system/copilot-secret.service <<'UNIT'
[Unit]
Description=Incident copilot: fetch the secrets from Secret Manager
After=network-online.target
Wants=network-online.target
[Service]
Type=oneshot
RemainAfterExit=yes
ExecStart=/usr/local/sbin/copilot-fetch-secret
UNIT

cat > /etc/systemd/system/copilot-detector.service <<'UNIT'
[Unit]
Description=Incident copilot: error-ratio detector, starts the agent team on an alert
After=docker.service copilot-secret.service
Wants=docker.service
Requires=copilot-secret.service
[Service]
User=copilot
WorkingDirectory=/opt/copilot
EnvironmentFile=/etc/copilot/settings.env
EnvironmentFile=/run/copilot/secret.env
ExecStart=/opt/copilot/.venv/bin/python -m detector.watcher $DETECTOR_ARGS
Restart=always
RestartSec=15
[Install]
WantedBy=multi-user.target
UNIT

# --host: the private network only. The firewall lets in the subnet that Cloud Run uses.
cat > /etc/systemd/system/copilot-fixes.service <<UNIT
[Unit]
Description=Incident copilot: applies approved fixes to the shop
After=docker.service copilot-secret.service
Wants=docker.service
Requires=copilot-secret.service
[Service]
User=copilot
WorkingDirectory=$APP
EnvironmentFile=/run/copilot/secret.env
ExecStart=$APP/.venv/bin/uvicorn --factory service.fixes:create_app --host $VM_IP --port 8090
Restart=always
RestartSec=15
[Install]
WantedBy=multi-user.target
UNIT

systemctl daemon-reload
systemctl restart copilot-secret
# Containers listen on all interfaces of the VM; the Google firewall decides who can reach them.
with_secrets() { as_copilot "set -a; . /run/copilot/secret.env; COPILOT_BIND=0.0.0.0; set +a; $1"; }

echo "--> containers (the first run downloads about 4 GB)"
with_secrets "docker compose up -d --wait kb-postgres copilot-jaeger"
[[ -n "$(docker ps -q --filter name='^frontend-proxy$')" ]] || as_copilot "COPILOT_BIND=0.0.0.0 scripts/start_demo.sh"

echo "--> knowledge base"
with_secrets ".venv/bin/python -m copilot.kb.ingest"

echo "--> detector and fix service"
systemctl enable -q copilot-detector copilot-fixes
systemctl restart copilot-detector copilot-fixes
rm -rf /tmp/copilot-setup /tmp/copilot-code.tgz
docker ps --format '{{.Names}}' | wc -l | xargs echo "containers running:"
sleep 3
systemctl is-active copilot-detector copilot-fixes
