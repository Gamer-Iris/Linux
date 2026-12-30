#!/bin/bash

######################################################################################################################################################
# ファイル   : capture-runtime-images.sh
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
# 稼働中のコンテナのイメージ情報を収集する。

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
LOG_DIR="${SCRIPT_DIR}/../logs"
OUTPUT_FILE="${1:-${LOG_DIR}/runtime-images-$(date -u '+%Y%m%dT%H%M%SZ').tsv}"
TMP_FILE="$(mktemp)"
trap 'rm -f "${TMP_FILE}"' EXIT

command -v kubectl >/dev/null 2>&1 || {
  echo "ERROR: kubectl が見つかりません" >&2
  exit 1
}

mkdir -p "$(dirname "${OUTPUT_FILE}")"
kubectl get pods --all-namespaces -o json > "${TMP_FILE}"

python3 - "${TMP_FILE}" "${OUTPUT_FILE}" <<'PY'
import datetime
import json
import pathlib
import sys

source = pathlib.Path(sys.argv[1])
destination = pathlib.Path(sys.argv[2])
data = json.loads(source.read_text(encoding="utf-8"))
application_namespaces = {
  "argocd", "cloudflare", "mariadb-phpmyadmin", "metallb-system",
  "minecraft", "monitoring", "navidrome", "rook-ceph", "rook-ceph-external",
  "sealed-secrets", "homepage",
}
rows = []
missing_digest = []
for pod in data.get("items", []):
  metadata = pod.get("metadata", {})
  namespace = metadata.get("namespace", "default")
  if namespace not in application_namespaces:
    continue
  pod_name = metadata.get("name", "")
  desired = {
    container.get("name", ""): container.get("image", "")
    for container in pod.get("spec", {}).get("containers", [])
  }
  for status in pod.get("status", {}).get("containerStatuses", []):
    name = status.get("name", "")
    image_id = status.get("imageID", "")
    rows.append((namespace, pod_name, name, desired.get(name, ""), image_id))
    if "sha256:" not in image_id:
      missing_digest.append(f"{namespace}/{pod_name}/{name}")

if not rows:
  raise SystemExit("ERROR: APL Podのruntime imageを取得できませんでした")
if missing_digest:
  raise SystemExit("ERROR: digestを確認できないAPL containerがあります: " + ", ".join(missing_digest))

captured_at = datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
with destination.open("w", encoding="utf-8", newline="\n") as handle:
  handle.write(f"# captured_at={captured_at}\n")
  handle.write("namespace\tpod\tcontainer\tdesired_image\truntime_image_id\n")
  for row in sorted(rows):
    handle.write("\t".join(row) + "\n")
print(f"runtime image digest snapshot: {destination} ({len(rows)} containers)")
PY
