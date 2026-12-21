#!/usr/bin/env bash
# Deploy the copilot to Cloud Run and the demo shop to one Compute Engine VM. See DEPLOYMENT.md.
#
#   deploy/gcp/deploy.sh plan     print every step of "up" without doing it (needs no Google account)
#   deploy/gcp/deploy.sh up       create everything (safe to run again: existing parts are kept)
#   deploy/gcp/deploy.sh update   put the current code on the VM and on Cloud Run
#   deploy/gcp/deploy.sh status   is everything running, and can the copilot reach the shop?
#   deploy/gcp/deploy.sh open     the copilot's page on http://localhost:8090 (Ctrl-C to close)
#   deploy/gcp/deploy.sh tunnel   the shop and both Jaegers on localhost (Ctrl-C to close)
#   deploy/gcp/deploy.sh ssh      a shell on the VM
#   deploy/gcp/deploy.sh stop     stop the VM (only its disk is billed)   |   start: start it again
#   deploy/gcp/deploy.sh down     delete everything this script created (asks first)
#
# Settings (environment variables): PROJECT, ZONE, MACHINE, DISK_GB, MODEL, LLM_RPM.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
PLAN=""
if [[ "${1:-}" == plan ]]; then       # from here on, "gcloud" only prints what it would run
  PLAN=1
  PROJECT="${PROJECT:-your-project-id}"
  exec 3>&1
  gcloud() {
    case "$*" in
      *"billing projects describe"*) echo True; return ;;
      *"config get-value account"*) echo you@example.com; return ;;
      *"status.url"*) echo https://copilot-example.a.run.app; return ;;
      *" describe "*) return 1 ;;     # nothing exists yet
      *"secrets create"*) cat >/dev/null ;;
    esac
    { printf 'gcloud'; printf ' %q' "$@"; echo; } >&3
  }
fi
PROJECT="${PROJECT:-$(gcloud config get-value project 2>/dev/null || true)}"
ZONE="${ZONE:-us-central1-a}"
REGION="${ZONE%-*}"
MACHINE="${MACHINE:-e2-standard-4}"
DISK_GB="${DISK_GB:-50}"
MODEL="${MODEL:-gemini-3.5-flash-lite}"
LLM_RPM="${LLM_RPM:-8}"

SERVICE=copilot
VM=copilot-vm
NET=copilot-net
SUBNET_RANGE=10.10.0.0/24
VM_IP=10.10.0.10                      # fixed, so Cloud Run always finds the shop
KEY_SECRET=copilot-gemini-key
DB_SECRET=copilot-database-url
FIX_SECRET=copilot-fix-token
SECRETS=("$KEY_SECRET" "$DB_SECRET" "$FIX_SECRET")
ACCOUNTS=(copilot-vm copilot-run copilot-build)

die() { echo "error: $*" >&2; exit 1; }
say() { printf '\n==> %s\n' "$*"; }
gc() { gcloud --project "$PROJECT" --quiet "$@"; }
exists() { gc "$@" >/dev/null 2>&1; }
email() { echo "$1@$PROJECT.iam.gserviceaccount.com"; }
vm_ssh() { gc compute ssh "$VM" --zone "$ZONE" --tunnel-through-iap "$@"; }
service_url() { gc run services describe "$SERVICE" --region "$REGION" --format 'value(status.url)'; }
retry() {                             # a new service account takes some seconds to become visible everywhere
  local attempt
  for attempt in 1 2 3 4 5 6 7 8; do
    "$@" >/dev/null 2>&1 && return 0
    sleep 5
  done
  "$@" >/dev/null                     # once more, with its error message
}

[[ -n "$PROJECT" && "$PROJECT" != "(unset)" ]] || die "no project: run 'gcloud config set project <id>' or set PROJECT"

# --------------------------------------------------------------------------- #
# Code: exactly the files git would commit (tracked, or new and not ignored). Never .env, runs/ or .venv.
# --------------------------------------------------------------------------- #
pack_code() {                         # pack_code <target.tgz>
  (cd "$ROOT" && git ls-files -z --cached --others --exclude-standard -- . ':!docs' |
    while IFS= read -r -d '' f; do [[ -e "$f" ]] && printf '%s\0' "$f"; done |
    COPYFILE_DISABLE=1 tar --null -czf "$1" -T -)
  if tar -tzf "$1" | grep -E '(^|/)\.env$' >/dev/null; then rm -f "$1"; die ".env would be uploaded"; fi
}

setup_vm() {
  local tmp
  tmp="$(mktemp -d)"
  pack_code "$tmp/copilot-code.tgz"
  gc compute scp "$tmp/copilot-code.tgz" "$VM:/tmp/copilot-code.tgz" --zone "$ZONE" --tunnel-through-iap
  rm -rf "$tmp"
  vm_ssh --command "sudo rm -rf /tmp/copilot-setup && mkdir /tmp/copilot-setup && \
    tar -xzf /tmp/copilot-code.tgz -C /tmp/copilot-setup && \
    sudo bash /tmp/copilot-setup/deploy/gcp/vm-setup.sh $VM_IP ${SECRETS[*]}"
}

deploy_service() {
  local tmp url env
  env="COPILOT_MODEL=$MODEL,COPILOT_LLM_RPM=$LLM_RPM,KB_CONNECT_TIMEOUT_SECONDS=15"
  env+=",PROMETHEUS_URL=http://$VM_IP:9090,OPENSEARCH_URL=http://$VM_IP:9200,JAEGER_URL=http://$VM_IP:16686/jaeger/ui"
  env+=",COPILOT_FIX_URL=http://$VM_IP:8090,COPILOT_OTLP_ENDPOINT=http://$VM_IP:4328/v1/traces"
  tmp="$(mktemp -d)"
  pack_code "$tmp/code.tgz"
  mkdir "$tmp/src" && tar -xzf "$tmp/code.tgz" -C "$tmp/src"
  gc run deploy "$SERVICE" --region "$REGION" --source "$tmp/src" \
    --build-service-account "projects/$PROJECT/serviceAccounts/$(email copilot-build)" \
    --service-account "$(email copilot-run)" --no-allow-unauthenticated \
    --network "$NET" --subnet "$NET" --vpc-egress private-ranges-only \
    --min-instances 0 --max-instances 1 --concurrency 20 --timeout 900 --cpu 1 --memory 1Gi \
    --set-env-vars "$env" \
    --set-secrets "GOOGLE_API_KEY=$KEY_SECRET:latest,KB_DATABASE_URL=$DB_SECRET:latest,COPILOT_FIX_TOKEN=$FIX_SECRET:latest"
  rm -rf "$tmp"
  for member in "serviceAccount:$(email copilot-vm)" "user:$(gcloud config get-value account 2>/dev/null)"; do
    gc run services add-iam-policy-binding "$SERVICE" --region "$REGION" --member "$member" --role roles/run.invoker >/dev/null
  done
  url="$(service_url)"
  say "The detector on the VM now sends its alerts to $url"
  vm_ssh --command "sudo sed -i 's|^DETECTOR_ARGS=.*|DETECTOR_ARGS=--cooldown 3600 --webhook $url|' /etc/copilot/settings.env && \
    sudo systemctl restart copilot-detector"
}

# --------------------------------------------------------------------------- #
# Create
# --------------------------------------------------------------------------- #
gemini_key() {
  if [[ -n "$PLAN" ]]; then printf 'not-read-in-a-plan'; return; fi
  "$ROOT/.venv/bin/python" -c 'import sys; from dotenv import dotenv_values
sys.stdout.write(dotenv_values(sys.argv[1]).get("GOOGLE_API_KEY") or sys.exit("GOOGLE_API_KEY is empty in .env"))' \
    "$ROOT/.env"
}
have_secret() { exists secrets describe "$1"; }
new_secret() { gc secrets create "$1" --replication-policy automatic --data-file=-; }

up() {
  [[ -n "$PLAN" || -f "$ROOT/.env" ]] || die "no .env with GOOGLE_API_KEY"
  [[ "$(gcloud billing projects describe "$PROJECT" --format='value(billingEnabled)' 2>/dev/null)" == True ]] ||
    die "billing is not enabled on project $PROJECT"

  say "APIs"
  gc services enable compute.googleapis.com secretmanager.googleapis.com iap.googleapis.com run.googleapis.com \
    cloudbuild.googleapis.com artifactregistry.googleapis.com

  say "Secrets: the Gemini key from .env, a new database password, a new token for the fix service (none is printed)"
  have_secret "$KEY_SECRET" || gemini_key | new_secret "$KEY_SECRET"
  have_secret "$DB_SECRET" || printf 'postgresql://copilot:%s@%s:5433/copilot' "$(openssl rand -hex 24)" "$VM_IP" | new_secret "$DB_SECRET"
  have_secret "$FIX_SECRET" || printf '%s' "$(openssl rand -hex 32)" | new_secret "$FIX_SECRET"

  say "Service accounts: one for the VM, one for Cloud Run, one for the build"
  for name in "${ACCOUNTS[@]}"; do
    exists iam service-accounts describe "$(email "$name")" ||
      gc iam service-accounts create "$name" --display-name "Incident copilot: $name"
  done
  for secret in "${SECRETS[@]}"; do   # the VM and Cloud Run may read these three secrets and nothing else
    for name in copilot-vm copilot-run; do
      retry gc secrets add-iam-policy-binding "$secret" --member "serviceAccount:$(email "$name")" \
        --role roles/secretmanager.secretAccessor
    done
  done
  retry gc projects add-iam-policy-binding "$PROJECT" --member "serviceAccount:$(email copilot-build)" \
    --role roles/run.builder --condition None

  say "Network: SSH only through Google's IAP, the shop's data only from the private network"
  exists compute networks describe "$NET" || gc compute networks create "$NET" --subnet-mode custom
  exists compute networks subnets describe "$NET" --region "$REGION" ||
    gc compute networks subnets create "$NET" --network "$NET" --region "$REGION" --range "$SUBNET_RANGE"
  exists compute firewall-rules describe "$NET-iap-ssh" ||
    gc compute firewall-rules create "$NET-iap-ssh" --network "$NET" --direction INGRESS --allow tcp:22 \
      --source-ranges 35.235.240.0/20
  # Prometheus, OpenSearch, Jaeger, Postgres, the copilot's own traces, the fix service.
  exists compute firewall-rules describe "$NET-internal" ||
    gc compute firewall-rules create "$NET-internal" --network "$NET" --direction INGRESS \
      --allow tcp:9090,tcp:9200,tcp:16686,tcp:5433,tcp:4328,tcp:8090 --source-ranges "$SUBNET_RANGE"

  say "VM: $MACHINE, $DISK_GB GB, $ZONE"
  exists compute instances describe "$VM" --zone "$ZONE" ||
    gc compute instances create "$VM" --zone "$ZONE" --machine-type "$MACHINE" \
      --image-family ubuntu-2404-lts-amd64 --image-project ubuntu-os-cloud \
      --boot-disk-size "${DISK_GB}GB" --boot-disk-type pd-balanced \
      --network "$NET" --subnet "$NET" --private-network-ip "$VM_IP" \
      --service-account "$(email copilot-vm)" --scopes cloud-platform \
      --shielded-secure-boot --metadata enable-oslogin=TRUE --labels app=incident-copilot

  say "Waiting for SSH"
  for attempt in $(seq 1 20); do
    vm_ssh --command true >/dev/null 2>&1 && break
    [[ $attempt == 20 ]] && die "the VM does not accept SSH"
    sleep 10
  done

  say "The shop, the databases, the detector and the fix service on the VM"
  setup_vm
  say "The copilot on Cloud Run"
  deploy_service
  if [[ -n "$PLAN" ]]; then say "This was only the plan. Nothing was created."; return; fi
  say "Done. Next: deploy/gcp/deploy.sh status, then deploy/gcp/deploy.sh open"
}

status() {
  gc compute instances describe "$VM" --zone "$ZONE" --format 'value(name,status,machineType.basename())'
  vm_ssh --command "sudo docker ps --format '{{.Names}}\t{{.Status}}' | sort; \
    systemctl is-active copilot-detector copilot-fixes; sudo journalctl -u copilot-detector -n 5 --no-pager" || true
  say "What the copilot on Cloud Run can reach"
  curl -sS -H @- "$(service_url)/status" <<<"Authorization: Bearer $(gcloud auth print-identity-token)"
  echo
}

# --------------------------------------------------------------------------- #
# Delete
# --------------------------------------------------------------------------- #
down() {
  echo "This deletes from project $PROJECT: Cloud Run service $SERVICE and its images, VM $VM and its disk"
  echo "(incidents, knowledge base), network $NET, the secrets ${SECRETS[*]}"
  echo "and the service accounts ${ACCOUNTS[*]}."
  read -r -p "Type 'delete' to go on: " answer
  [[ "$answer" == delete ]] || die "nothing deleted"
  gc run services delete "$SERVICE" --region "$REGION" || true
  gc artifacts repositories delete cloud-run-source-deploy --location "$REGION" || true
  gc compute instances delete "$VM" --zone "$ZONE" || true
  gc compute firewall-rules delete "$NET-iap-ssh" "$NET-internal" || true
  for secret in "${SECRETS[@]}"; do gc secrets delete "$secret" || true; done
  for name in "${ACCOUNTS[@]}"; do gc iam service-accounts delete "$(email "$name")" || true; done
  if gc compute networks subnets delete "$NET" --region "$REGION" && gc compute networks delete "$NET"; then
    echo "Everything is deleted."
  else
    echo "Cloud Run still holds addresses in the network. It costs nothing. Run 'down' again in two hours."
  fi
}

case "${1:-}" in
  plan | up) up ;;
  update) setup_vm; deploy_service ;;
  status) status ;;
  open)
    echo "Open http://localhost:8090 (the first page can take a few seconds)"
    gcloud --project "$PROJECT" run services proxy "$SERVICE" --region "$REGION" --port 8090 ;;
  tunnel)
    echo "shop http://localhost:8080   shop traces http://localhost:16686/jaeger/ui   copilot traces http://localhost:16687"
    vm_ssh -- -N -L 8080:localhost:8080 -L 16686:localhost:16686 -L 16687:localhost:16687 ;;
  ssh) vm_ssh ;;
  stop) gc compute instances stop "$VM" --zone "$ZONE" ;;
  start) gc compute instances start "$VM" --zone "$ZONE" ;;
  down) down ;;
  *) sed -n '2,15p' "$0"; exit 2 ;;
esac
