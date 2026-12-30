#!/bin/bash

######################################################################################################################################################
# ファイル   : check-local-tools.sh
# 引数       : [--fail-on-outdated]
# 復帰値     : 0 正常終了
#            : 1 --fail-on-outdated 指定時に outdated / missing / version_unknown / api_error / asset_not_found がある
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

set -euo pipefail

# GitHub Releasesで管理するローカルCLIの最新版と手元の版の差を検出する。
# この script は検知専用であり、sudo install や /usr/local/bin の更新は行わない。

FAIL_ON_OUTDATED=0

######################################################################################################################################################
# usage 関数
# 実行モードとオプションの使い方を表示する。
# @return ヘルプを標準出力へ出す。
######################################################################################################################################################
function usage() {
  cat <<EOF
使用方法: $(basename "$0") [OPTIONS]

OPTIONS:
  --fail-on-outdated  outdated / missing / version_unknown / api_error / asset_not_found がある場合に exit 1
  -h, --help          このヘルプを表示
EOF
}

######################################################################################################################################################
# normalize_version 関数
# 版比較用に先頭のv/Vとbuild metadataを除く。
# @param  $1 : 版の文字列
# @return 正規化した版を標準出力へ出す。
######################################################################################################################################################
function normalize_version() {
  local version="$1"
  version="${version#v}"
  version="${version#V}"
  version="${version%%+*}"
  printf '%s' "${version}"
}

######################################################################################################################################################
# cleanup 関数
# trap から間接的に呼び出す。
######################################################################################################################################################
# shellcheck disable=SC2329
function cleanup() {
  if [[ -n "${CURL_CONFIG:-}" && -f "${CURL_CONFIG}" ]]; then
    rm -f "${CURL_CONFIG}"
  fi
}

######################################################################################################################################################
# create_curl_config 関数
# GitHub APIの共通ヘッダーと任意トークンを、所有者だけが読める一時設定へ書く。
# @return なし。保存先をCURL_CONFIGへ設定する。
######################################################################################################################################################
function create_curl_config() {
  if [[ -n "${GITHUB_TOKEN:-}" && ! "${GITHUB_TOKEN}" =~ ^[A-Za-z0-9_.-]+$ ]]; then
    echo "GitHub token format is invalid; value suppressed" >&2
    return 1
  fi
  CURL_CONFIG="$(mktemp)"
  chmod 600 "${CURL_CONFIG}"

  {
    printf '%s\n' 'header = "Accept: application/vnd.github+json"'
    printf '%s\n' 'header = "X-GitHub-Api-Version: 2022-11-28"'
    if [[ -n "${GITHUB_TOKEN:-}" ]]; then
      printf 'header = "Authorization: Bearer %s"\n' "${GITHUB_TOKEN}"
    fi
  } > "${CURL_CONFIG}"
}

######################################################################################################################################################
# detect_arch 関数
# 端末のCPU種別を配布物名のamd64/arm64へ対応付ける。
# @return 対応するarch名、不明ならunknownを標準出力へ出す。
######################################################################################################################################################
function detect_arch() {
  case "$(uname -m)" in
    x86_64|amd64) echo "amd64" ;;
    aarch64|arm64) echo "arm64" ;;
    *) echo "unknown" ;;
  esac
}

######################################################################################################################################################
# asset_url_for_tool 関数
# Releaseのassetsから道具ごとのLinux・CPU種別に一致する配布物を探す。
# @param  $1 : 道具名
# @param  $2 : CPU種別
# @note   標準入力: Release JSON
# @return 最初の一致URL、見つからなければ空を標準出力へ出す。
######################################################################################################################################################
function asset_url_for_tool() {
  local tool="$1"
  local arch="$2"
  python3 -c '
import json
import sys

tool = sys.argv[1]
arch = sys.argv[2]

try:
  payload = json.load(sys.stdin)
except json.JSONDecodeError:
  raise SystemExit(0)

assets = payload.get("assets", [])

def names_matching(pred):
  return [
    asset.get("browser_download_url", "")
    for asset in assets
    if pred(asset.get("name", "")) and asset.get("browser_download_url")
  ]

if tool == "kubeseal":
  candidates = names_matching(lambda name: name.startswith("kubeseal-") and f"linux-{arch}.tar.gz" in name)
elif tool == "yq":
  exact = f"yq_linux_{arch}"
  candidates = names_matching(lambda name: name == exact)
  if not candidates:
    candidates = names_matching(lambda name: name == f"{exact}.tar.gz")
elif tool == "argocd":
  candidates = names_matching(lambda name: name == f"argocd-linux-{arch}")
elif tool == "kubeconform":
  candidates = names_matching(lambda name: name.startswith("kubeconform-linux-") and f"linux-{arch}.tar.gz" in name)
else:
  candidates = []

print(candidates[0] if candidates else "")
' "${tool}" "${arch}"
}

######################################################################################################################################################
# latest_release_info 関数
# 公式Releaseのlatest tagと対象配布物を照会し、取得失敗と配布物不在を区別する。
# @param  $1 : repository
# @param  $2 : 道具名
# @param  $3 : CPU種別
# @return tag・状態・理由をタブ区切りで返す。
######################################################################################################################################################
function latest_release_info() {
  local repo="$1"
  local tool="$2"
  local arch="$3"
  local response=""
  local tag=""
  local asset_url=""

  if ! response="$(curl -fsSL --config "${CURL_CONFIG}" "https://api.github.com/repos/${repo}/releases/latest" 2>/dev/null)"; then
    printf 'unknown\tapi_error\tGitHub API request failed; check network, rate limit, or token auth\n'
    return
  fi

  tag="$(printf '%s' "${response}" | python3 -c '
import json
import sys

try:
  payload = json.load(sys.stdin)
except json.JSONDecodeError:
  print("")
  raise SystemExit(0)

print(payload.get("tag_name", "") or "")
')"

  if [[ -z "${tag}" ]]; then
    printf 'unknown\tapi_error\tlatest release response did not include tag_name\n'
    return
  fi

  if [[ "${arch}" == "unknown" ]]; then
    printf '%s\tasset_not_found\tunsupported local architecture\n' "${tag}"
    return
  fi

  asset_url="$(printf '%s' "${response}" | asset_url_for_tool "${tool}" "${arch}")"
  if [[ -z "${asset_url}" ]]; then
    printf '%s\tasset_not_found\tmatching linux-%s asset was not found\n' "${tag}" "${arch}"
    return
  fi

  printf '%s\tok\tlatest release and asset resolved\n' "${tag}"
}

######################################################################################################################################################
# local_version_for_command 関数
# インストール済みCLIの版表示を取り、ANSI制御文字を除いて版番号を抽出する。
# @param  $1 : コマンド名
# @return 不在ならmissing、抽出不可なら空、それ以外は版。
######################################################################################################################################################
function local_version_for_command() {
  local command_name="$1"
  local raw=""

  if ! command -v "${command_name}" >/dev/null 2>&1; then
    printf '%s' "missing"
    return
  fi

  case "${command_name}" in
    kubeseal)
      raw="$("${command_name}" --version 2>&1 || true)"
      ;;
    yq)
      raw="$("${command_name}" --version 2>&1 || true)"
      ;;
    argocd)
      raw="$("${command_name}" version --client --short 2>&1 || true)"
      ;;
    kubeconform)
      raw="$("${command_name}" -v 2>&1 || true)"
      ;;
    *)
      raw="$("${command_name}" --version 2>&1 || true)"
      ;;
  esac

  printf '%s' "${raw}" \
    | sed -E 's/\x1B\[[0-9;]*[A-Za-z]//g' \
    | grep -Eo 'v?[0-9]+(\.[0-9]+){1,3}([-+][0-9A-Za-z.-]+)?' \
    | head -n 1 \
    || true
}

######################################################################################################################################################
# status_for_versions 関数
# 公式取得結果を優先し、ローカルの不在・不明・一致・差異を分類する。
# @param  $1 : ローカル版
# @param  $2 : latest版
# @param  $3 : 公式照会の状態
# @return 比較状態。outdatedは新旧の大小ではなく版の差を表す。
######################################################################################################################################################
function status_for_versions() {
  local local_version="$1"
  local latest_version="$2"
  local latest_status="$3"

  if [[ "${latest_status}" != "ok" ]]; then
    printf '%s' "${latest_status}"
    return
  fi

  if [[ "${local_version}" == "missing" ]]; then
    printf '%s' "missing"
    return
  fi

  if [[ -z "${local_version}" || "${local_version}" == "unknown" ]]; then
    printf '%s' "version_unknown"
    return
  fi

  if [[ "$(normalize_version "${local_version}")" == "$(normalize_version "${latest_version}")" ]]; then
    printf '%s' "current"
  else
    printf '%s' "outdated"
  fi
}

######################################################################################################################################################
# reason_for_status 関数
# 比較結果を表に載せる短い理由へ変換する。
# @param  $1 : 状態
# @param  $2 : 公式照会で得た理由
# @return 理由の文字列。
######################################################################################################################################################
function reason_for_status() {
  local status="$1"
  local latest_reason="$2"

  case "${status}" in
    current) printf '%s' "local matches latest" ;;
    outdated) printf '%s' "local differs from latest" ;;
    missing) printf '%s' "command not found" ;;
    version_unknown) printf '%s' "local version command failed" ;;
    api_error|asset_not_found) printf '%s' "${latest_reason}" ;;
    *) printf '%s' "unknown status" ;;
  esac
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --fail-on-outdated)
      FAIL_ON_OUTDATED=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "ERROR: 不明な引数: $1" >&2
      usage >&2
      exit 1
      ;;
  esac
done

declare -a TOOL_NAMES=(
  kubeseal
  yq
  argocd
  kubeconform
)

declare -A TOOL_REPOS=(
  [kubeseal]="bitnami-labs/sealed-secrets"
  [yq]="mikefarah/yq"
  [argocd]="argoproj/argo-cd"
  [kubeconform]="yannh/kubeconform"
)

trap cleanup EXIT
CURL_CONFIG=""
create_curl_config
arch="$(detect_arch)"
exit_status=0
output="| Tool | Repository | Local version | Latest tag | Status | Reason |"
output+=$'\n''|---|---|---|---|---|---|'

for tool in "${TOOL_NAMES[@]}"; do
  repo="${TOOL_REPOS[${tool}]}"
  IFS=$'\t' read -r latest_tag latest_status latest_reason < <(latest_release_info "${repo}" "${tool}" "${arch}")
  local_version="$(local_version_for_command "${tool}")"

  if [[ -z "${local_version}" ]]; then
    local_version="unknown"
  fi

  status="$(status_for_versions "${local_version}" "${latest_tag}" "${latest_status}")"
  reason="$(reason_for_status "${status}" "${latest_reason}")"

  case "${status}" in
    current) ;;
    outdated|missing|version_unknown|api_error|asset_not_found)
      exit_status=1
      ;;
    *)
      status="version_unknown"
      reason="unknown status"
      exit_status=1
      ;;
  esac

  output+=$'\n'"| ${tool} | ${repo} | ${local_version} | ${latest_tag} | ${status} | ${reason} |"
done

printf '%s\n' "${output}"

if [[ -n "${GITHUB_STEP_SUMMARY:-}" ]]; then
  printf '%s\n' "${output}" >> "${GITHUB_STEP_SUMMARY}"
fi

if [[ ${FAIL_ON_OUTDATED} -eq 1 && ${exit_status} -ne 0 ]]; then
  exit 1
fi

exit 0
