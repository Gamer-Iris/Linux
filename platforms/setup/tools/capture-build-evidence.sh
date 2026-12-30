#!/bin/bash

######################################################################################################################################################
# ファイル   : capture-build-evidence.sh
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
# 構築後の状態と版の確認結果を記録する。

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../../.." && pwd)"
LOG_DIR="${SCRIPT_DIR}/../logs"
SETTINGS_FILE="${REPO_ROOT}/platforms/settings/settings_secret.yml"
OUTPUT_FILE="${1:-${LOG_DIR}/build-evidence-$(date -u '+%Y%m%dT%H%M%SZ').txt}"
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "${TMP_DIR}"' EXIT

for command_name in kubectl argocd git yq python3; do
  if ! command -v "${command_name}" >/dev/null 2>&1; then
    echo "ERROR: 構築証跡の採取に必要なコマンドが見つかりません: ${command_name}" >&2
    exit 1
  fi
done

if [[ ! -f "${SETTINGS_FILE}" ]]; then
  echo "ERROR: settings_secret.yml が見つかりません: ${SETTINGS_FILE}" >&2
  exit 1
fi

mkdir -p "$(dirname "${OUTPUT_FILE}")"

ORIGIN_URL="$(git -C "${REPO_ROOT}" remote get-url origin)"
REPOSITORY_ID="$(python3 "${SCRIPT_DIR}/sanitize_repository_remote.py" "${ORIGIN_URL}")"
unset ORIGIN_URL

kubectl get nodes -o json > "${TMP_DIR}/nodes.json"
kubectl get pods --all-namespaces -o json > "${TMP_DIR}/pods.json"
kubectl get pvc --all-namespaces -o json > "${TMP_DIR}/pvcs.json"
argocd app list --port-forward --port-forward-namespace argocd -o json > "${TMP_DIR}/applications.json"

python3 - "${TMP_DIR}" <<'PY'
import json
import pathlib
import sys

root = pathlib.Path(sys.argv[1])
nodes = json.loads((root / "nodes.json").read_text(encoding="utf-8"))
pods = json.loads((root / "pods.json").read_text(encoding="utf-8"))
pvcs = json.loads((root / "pvcs.json").read_text(encoding="utf-8"))
applications = json.loads((root / "applications.json").read_text(encoding="utf-8"))

errors = []
if not nodes.get("items"):
  errors.append("Kubernetes nodeを取得できませんでした")
if not pods.get("items"):
  errors.append("Kubernetes Podを取得できませんでした")
if not pvcs.get("items"):
  errors.append("Kubernetes PVCを取得できませんでした")
if not applications:
  errors.append("Argo CD Applicationを取得できませんでした")

for node in nodes.get("items", []):
  name = node.get("metadata", {}).get("name", "<unknown>")
  conditions = node.get("status", {}).get("conditions", [])
  ready = next((item for item in conditions if item.get("type") == "Ready"), {})
  if ready.get("status") != "True":
    errors.append(f"node not Ready: {name}")

for pod in pods.get("items", []):
  namespace = pod.get("metadata", {}).get("namespace", "default")
  name = pod.get("metadata", {}).get("name", "<unknown>")
  phase = pod.get("status", {}).get("phase", "Unknown")
  if pod.get("metadata", {}).get("deletionTimestamp"):
    errors.append(f"pod deleting: {namespace}/{name}")
    continue
  if phase in {"Succeeded"}:
    continue
  statuses = pod.get("status", {}).get("containerStatuses", [])
  conditions = pod.get("status", {}).get("conditions", [])
  ready = next((item for item in conditions if item.get("type") == "Ready"), {})
  if (phase != "Running" or ready.get("status") != "True" or not statuses
    or any(not status.get("ready", False) for status in statuses)):
    errors.append(f"pod not Ready: {namespace}/{name} phase={phase}")

for pvc in pvcs.get("items", []):
  namespace = pvc.get("metadata", {}).get("namespace", "default")
  name = pvc.get("metadata", {}).get("name", "<unknown>")
  phase = pvc.get("status", {}).get("phase", "Unknown")
  if phase != "Bound" or pvc.get("metadata", {}).get("deletionTimestamp"):
    errors.append(f"PVC not usable: {namespace}/{name} phase={phase}")

for application in applications:
  metadata = application.get("metadata", {})
  status = application.get("status", {})
  name = metadata.get("name", "<unknown>")
  sync = status.get("sync", {}).get("status", "Unknown")
  health = status.get("health", {}).get("status", "Unknown")
  if sync != "Synced" or health != "Healthy":
    errors.append(f"Argo CD application unhealthy: {name} sync={sync} health={health}")

if errors:
  for error in errors:
    print(f"ERROR: {error}", file=sys.stderr)
  raise SystemExit(1)
PY

{
  echo "captured_at=$(date -u '+%Y-%m-%dT%H:%M:%SZ')"
  echo "repository=${REPOSITORY_ID}"
  echo "commit=$(git -C "${REPO_ROOT}" rev-parse HEAD)"
  echo "branch=$(git -C "${REPO_ROOT}" branch --show-current)"
  echo "upstream=$(git -C "${REPO_ROOT}" rev-parse --abbrev-ref --symbolic-full-name '@{u}')"
  yq eval '
    "kubernetes.version_minor=" + (.kubernetes.version_minor | tostring),
    "versions.resolved_at=" + (.versions.resolved_at | tostring),
    "versions.compatibility_reviewed=" + (.versions.compatibility_reviewed | tostring),
    "versions.compatibility_reviewed_at=" + (.versions.compatibility_reviewed_at | tostring),
    "versions.helm=" + (.versions.helm | tostring),
    "versions.calico=" + (.versions.calico | tostring),
    "versions.rook_chart=" + (.versions.rook_chart | tostring),
    "versions.sealed_secrets_chart=" + (.versions.sealed_secrets_chart | tostring),
    "versions.smb_csi_chart=" + (.versions.smb_csi_chart | tostring),
    "versions.monitoring_chart=" + (.versions.monitoring_chart | tostring),
    "versions.metallb_chart=" + (.versions.metallb_chart | tostring),
    "versions.argocd_chart=" + (.versions.argocd_chart | tostring)
  ' "${SETTINGS_FILE}"
  echo
  echo "[nodes]"
  kubectl get nodes -o wide
  echo
  echo "[pods]"
  kubectl get pods --all-namespaces -o wide
  echo
  echo "[pvcs]"
  kubectl get pvc --all-namespaces -o wide
  echo
  echo "[argocd-applications]"
  argocd app list --port-forward --port-forward-namespace argocd
} > "${OUTPUT_FILE}"

chmod 600 "${OUTPUT_FILE}"
echo "build evidence: ${OUTPUT_FILE}"
