#!/bin/bash

######################################################################################################################################################
# ファイル   : update-local-tools.sh
# 引数       : [--apply] [--tool NAME] [--prefix PATH] [--list]
# 復帰値     : 0 正常終了
#            : 1 異常終了
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

set -euo pipefail

# GitHub Releases 管理の local CLI を手動更新する。
# デフォルトは dry-run であり、--apply 指定時だけ download / install を実行する。

APPLY=0
PREFIX="/usr/local"
LIST_ONLY=0
REQUESTED_TOOLS=()
SUMMARY_ROWS=()

######################################################################################################################################################
# usage 関数
# 実行モードとオプションの使い方を表示する。
# @param  なし
# @return ヘルプを標準出力へ書く。
######################################################################################################################################################
function usage() {
  cat <<EOF
使用方法: $(basename "$0") [OPTIONS]

OPTIONS:
  --apply        実際に download / install を実行する（省略時は dry-run）
  --tool NAME    指定 tool だけ対象にする。複数回指定可
  --prefix PATH  install prefix を指定する（既定: /usr/local）
  --list         対象 tool 一覧を表示して終了
  -h, --help     このヘルプを表示
EOF
}

######################################################################################################################################################
# log 関数
# メッセージを通常のログに出力する。
# @param  $@ : 表示する文字列
# @return 標準出力へ書く。
######################################################################################################################################################
function log() {
  echo "[update-local-tools] $*"
}

######################################################################################################################################################
# log_error 関数
# エラーメッセージを出力する。
# @param  $@ : 表示する文字列
# @return 標準エラーへ書く。
######################################################################################################################################################
function log_error() {
  echo "[update-local-tools][ERROR] $*" >&2
}

######################################################################################################################################################
# normalize_version 関数
# 版比較のため先頭のvとビルド情報を除く。
# @param  $1 : 版文字列
# @return 比較用の版文字列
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
# API認証をコマンド引数へ出さず、権限600のcurl設定へ渡す。
# @param  なし
# @note   GITHUB_TOKENを任意に参照
# @return CURL_CONFIGへ一時ファイルのパスを設定する。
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
# 配布物に対応するCPU種別へ変換し、未対応CPUでは止める。
# @param  なし
# @return amd64またはarm64
######################################################################################################################################################
function detect_arch() {
  case "$(uname -m)" in
    x86_64|amd64) echo "amd64" ;;
    aarch64|arm64) echo "arm64" ;;
    *)
      log_error "未対応アーキテクチャです: $(uname -m)"
      exit 1
      ;;
  esac
}

######################################################################################################################################################
# github_release_json 関数
# 承認済みの固定版に一致するReleaseだけを取得する。
# @param  $1 : GitHubリポジトリ
# @param  $2 : 版ロックのキー
# @return ReleaseのJSON。取得失敗は非0。
######################################################################################################################################################
function github_release_json() {
  local repo="$1" key="$2" selected
  [[ "${key}" != argocd ]] || key=argocd_cli
  selected="$(python3 "$(dirname "${BASH_SOURCE[0]}")/../core/version_lock.py" get "${key}")" || return 1
  curl -fsSL --config "${CURL_CONFIG}" "https://api.github.com/repos/${repo}/releases/tags/${selected}" 2>/dev/null
}

######################################################################################################################################################
# json_field 関数
# Releaseの単一フィールドを取り出す。
# @param  $1 : フィールド名
# @note   標準入力のJSON
# @return 値。JSON不正・欠落・nullは空文字。
######################################################################################################################################################
function json_field() {
  local field="$1"
  python3 -c '
import json
import sys

field = sys.argv[1]
try:
  payload = json.load(sys.stdin)
except json.JSONDecodeError:
  print("")
  raise SystemExit(0)

value = payload.get(field, "")
print(value if value is not None else "")
' "${field}"
}

######################################################################################################################################################
# asset_url_for_tool 関数
# ツールごとの配布名とCPU種別から対象assetを選ぶ。
# @param  $1 : ツール名
# @param  $2 : CPU種別
# @note   標準入力のRelease JSON
# @return 最初に一致するURL。該当なしは空文字。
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
# verify_asset_digest 関数
# 取得物を展開・実行する前にReleaseのSHA-256と照合する。
# @param  $1 : Release JSON
# @param  $2 : 取得URL
# @param  $3 : 保存ファイル
# @return 一意なdigestとの一致は0。欠落・重複・不一致は非0。
######################################################################################################################################################
function verify_asset_digest() {
  local release_json="$1" asset_url="$2" asset_path="$3" expected actual
  expected="$(printf '%s' "${release_json}" | python3 -c '
import json, re, sys
assets = [a for a in json.load(sys.stdin).get("assets", [])
  if a.get("browser_download_url") == sys.argv[1]]
if len(assets) != 1 or not re.fullmatch(r"sha256:[0-9a-fA-F]{64}", assets[0].get("digest") or ""):
  sys.exit("Release assetのSHA-256が欠落・不正・重複しています")
print(assets[0]["digest"].split(":", 1)[1].lower())
' "${asset_url}")" || return 1
  actual="$(sha256sum "${asset_path}")" || return 1
  actual="${actual%% *}"
  if [[ "${actual}" != "${expected}" ]]; then
    log_error "Release assetのSHA-256が一致しません。展開・実行・配置を中止します"
    return 1
  fi
}

######################################################################################################################################################
# local_version_for_command 関数
# 指定した実行ファイルの版を調べ、別prefixへの誤った代替を防ぐ。
# @param  $1 : コマンド名
# @param  $2 : 実行パス
# @param  $3 : PATHへの代替を許す場合1
# @return 抽出した版。未配置はmissing、抽出不能は空文字。
######################################################################################################################################################
function local_version_for_command() {
  local command_name="$1"
  local command_path="$2"
  local allow_path_fallback="$3"
  local raw=""

  if [[ -z "${command_path}" ]]; then
    if [[ "${allow_path_fallback}" != "1" ]]; then
      printf '%s' "missing"
      return
    fi
    if ! command_path="$(command -v "${command_name}" 2>/dev/null)"; then
      printf '%s' "missing"
      return
    fi
  fi

  if [[ ! -x "${command_path}" ]]; then
    printf '%s' "missing"
    return
  fi

  case "${command_name}" in
    kubeseal)
      raw="$("${command_path}" --version 2>&1 || true)"
      ;;
    yq)
      raw="$("${command_path}" --version 2>&1 || true)"
      ;;
    argocd)
      raw="$("${command_path}" version --client --short 2>&1 || true)"
      ;;
    kubeconform)
      raw="$("${command_path}" -v 2>&1 || true)"
      ;;
    *)
      raw="$("${command_path}" --version 2>&1 || true)"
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
# 取得状態を優先して判定し、固定版とローカル版の一致を分類する。
# @param  $1 : ローカル版
# @param  $2 : 固定版
# @param  $3 : Release取得状態
# @param  $4 : asset取得状態
# @return 状態文字列。outdatedは大小ではなく版の不一致を表す。
######################################################################################################################################################
function status_for_versions() {
  local local_version="$1"
  local latest_version="$2"
  local release_status="$3"
  local asset_status="$4"

  if [[ "${release_status}" != "ok" ]]; then
    printf '%s' "${release_status}"
    return
  fi

  if [[ "${asset_status}" != "ok" ]]; then
    printf '%s' "${asset_status}"
    return
  fi

  if [[ "${local_version}" == "missing" ]]; then
    printf '%s' "missing"
    return
  fi

  if [[ -z "${local_version}" || "${local_version}" == "unknown" || "${latest_version}" == "unknown" ]]; then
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
# 一覧用に状態の理由を短い文へ変換する。
# @param  $1 : 状態
# @param  $2 : 取得失敗の詳細
# @return 理由の文字列
######################################################################################################################################################
function reason_for_status() {
  local status="$1"
  local detail="$2"

  case "${status}" in
    current) printf '%s' "local matches reviewed lock" ;;
    outdated) printf '%s' "local differs from reviewed lock" ;;
    missing) printf '%s' "command not found" ;;
    version_unknown) printf '%s' "local version command failed" ;;
    api_error|asset_not_found) printf '%s' "${detail}" ;;
    *) printf '%s' "unknown status" ;;
  esac
}

######################################################################################################################################################
# add_summary_row 関数
# 処理前の版と判定を一覧へ蓄積する。
# @param  $1 : ツール
# @param  $2 : ローカル版
# @param  $3 : 固定tag
# @param  $4 : 状態
# @param  $5 : 理由
# @param  $6 : 配置先
# @return SUMMARY_ROWSへ1行追加する。
######################################################################################################################################################
function add_summary_row() {
  local tool="$1"
  local local_version="$2"
  local latest_tag="$3"
  local status="$4"
  local reason="$5"
  local install_path="$6"

  SUMMARY_ROWS+=("| ${tool} | ${local_version} | ${latest_tag} | ${status} | ${reason} | ${install_path} |")
}

######################################################################################################################################################
# print_summary 関数
# 全対象の版比較結果を表で出力する。
# @param  なし
# @return SUMMARY_ROWSを標準出力へ書く。
######################################################################################################################################################
function print_summary() {
  echo
  echo "| Tool | Local version | Approved tag | Status | Reason | Install path |"
  echo "|---|---|---|---|---|---|"
  for row in "${SUMMARY_ROWS[@]}"; do
    echo "${row}"
  done
}

######################################################################################################################################################
# install_binary 関数
# 検証済みの実行ファイルを0755で指定先へ配置する。
# @param  $1 : 元ファイル
# @param  $2 : 配置先
# @return 配置結果。書き込み権限がない場合だけsudoを使う。
######################################################################################################################################################
function install_binary() {
  local source_path="$1"
  local install_path="$2"
  local install_dir
  install_dir="$(dirname "${install_path}")"

  log "install: ${source_path} -> ${install_path}"

  if [[ ! -d "${install_dir}" ]]; then
    if mkdir -p "${install_dir}" 2>/dev/null; then
      :
    else
      sudo mkdir -p "${install_dir}" || return 1
    fi
  fi

  if [[ -w "${install_dir}" ]]; then
    install -m 0755 "${source_path}" "${install_path}"
  else
    sudo install -m 0755 "${source_path}" "${install_path}"
  fi
}

######################################################################################################################################################
# extract_binary_from_asset 関数
# アーカイブから対象名の実行ファイルを選び、単体配布物も扱う。
# @param  $1 : ツール名
# @param  $2 : 配布物のパス
# @param  $3 : 一時フォルダ
# @return 実行可能にした候補のパス。見つからなければ停止。
######################################################################################################################################################
function extract_binary_from_asset() {
  local tool="$1"
  local asset_path="$2"
  local work_dir="$3"
  local extract_dir="${work_dir}/extract"
  local binary_path=""

  mkdir -p "${extract_dir}" || return 1

  case "${asset_path}" in
    *.tar.gz|*.tgz)
      binary_path="$(python3 - "${tool}" "${asset_path}" "${extract_dir}" <<'PY_ARCHIVE'
import os
from pathlib import Path, PurePosixPath
import shutil
import sys
import tarfile

name, source, folder = sys.argv[1:]
with tarfile.open(source, 'r:gz') as archive:
  members = archive.getmembers()
  seen = set()
  matches = []
  for member in members:
    path = PurePosixPath(member.name)
    if (path.is_absolute() or '..' in path.parts or '\\' in member.name
      or ':' in member.name or member.name in seen
      or not (member.isfile() or member.isdir())):
      raise SystemExit('Archive member refused')
    seen.add(member.name)
    if member.isfile() and path.name == name:
      matches.append(member)
  if len(matches) != 1 or not 0 < matches[0].size <= 512 * 1024 * 1024:
    raise SystemExit('Archive binary refused')
  destination = Path(folder) / name
  descriptor = os.open(destination, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
  try:
    with os.fdopen(descriptor, 'wb') as output, archive.extractfile(matches[0]) as content:
      shutil.copyfileobj(content, output)
  except BaseException:
    destination.unlink(missing_ok=True)
    raise
print(destination)
PY_ARCHIVE
)" || return 1
      ;;
    *)
      binary_path="${asset_path}"
      ;;
  esac

  if [[ -z "${binary_path}" || ! -f "${binary_path}" ]]; then
    log_error "${tool} binary を asset から見つけられませんでした"
    exit 1
  fi

  chmod 755 "${binary_path}" || return 1
  printf '%s' "${binary_path}"
}

######################################################################################################################################################
# update_tool 関数
# 固定版との差を調べ、適用指定時だけdigestと実行版を検証して配置する。
# @param  $1 : ツール名
# @param  $2 : CPU種別
# @return 適用中の取得・検証・配置失敗は非0。dry-runは変更しない。
######################################################################################################################################################
function update_tool() {
  local tool="$1"
  local repo="${TOOL_REPOS[${tool}]}"
  local command_name="${TOOL_COMMANDS[${tool}]}"
  local arch="$2"
  local install_path="${PREFIX%/}/bin/${command_name}"
  local release_json latest_tag local_version local_command_path status asset_url asset_name
  local release_status="ok"
  local asset_status="ok"
  local error_detail=""
  local reason=""
  local allow_path_fallback=0

  log "check: ${tool} (${repo})"

  if ! release_json="$(github_release_json "${repo}" "${tool}")"; then
    latest_tag="unknown"
    asset_url=""
    release_status="api_error"
    error_detail="GitHub API request failed; check network, rate limit, or token auth"
  else
    latest_tag="$(printf '%s' "${release_json}" | json_field tag_name)"
    if [[ -z "${latest_tag}" ]]; then
      latest_tag="unknown"
      release_status="api_error"
      error_detail="latest release response did not include tag_name"
      asset_url=""
    else
      asset_url="$(printf '%s' "${release_json}" | asset_url_for_tool "${tool}" "${arch}")"
      if [[ -z "${asset_url}" ]]; then
        asset_status="asset_not_found"
        error_detail="matching linux-${arch} asset was not found"
      fi
    fi
  fi

  if [[ -x "${install_path}" ]]; then
    local_command_path="${install_path}"
  elif [[ "${PREFIX%/}" == "/usr/local" ]]; then
    local_command_path="$(command -v "${command_name}" 2>/dev/null || true)"
    allow_path_fallback=1
  else
    local_command_path=""
  fi

  local_version="$(local_version_for_command "${command_name}" "${local_command_path}" "${allow_path_fallback}")"
  if [[ -z "${local_version}" ]]; then
    local_version="unknown"
  fi

  status="$(status_for_versions "${local_version}" "${latest_tag}" "${release_status}" "${asset_status}")"
  reason="$(reason_for_status "${status}" "${error_detail}")"
  add_summary_row "${tool}" "${local_version}" "${latest_tag}" "${status}" "${reason}" "${install_path}"
  log "status: ${tool} local=${local_version} latest=${latest_tag} status=${status} reason=${reason} install_path=${install_path}"

  if [[ "${status}" == "current" ]]; then
    log "skip: ${tool} は latest です"
    return
  fi

  if [[ "${status}" == "api_error" || "${status}" == "asset_not_found" ]]; then
    log_error "skip: ${tool}: ${reason}"
    if [[ ${APPLY} -eq 1 ]]; then
      return 1
    fi
    return 0
  fi

  asset_name="$(basename "${asset_url}")"
  if [[ ${APPLY} -eq 0 ]]; then
    log "dry-run: ${tool} ${local_version} -> ${latest_tag}"
    log "dry-run: download ${asset_name}"
    log "dry-run: install to ${install_path}"
    return
  fi

  log "apply: ${tool} ${local_version} -> ${latest_tag}"
  log "download: ${asset_name}"

  (
    tmp_dir="$(mktemp -d)" || exit 1
    trap 'rm -rf "${tmp_dir}"' EXIT
    asset_path="${tmp_dir}/${asset_name}"

    curl -fsSL "${asset_url}" -o "${asset_path}" || exit 1
    verify_asset_digest "${release_json}" "${asset_url}" "${asset_path}" || exit 1
    binary_path="$(extract_binary_from_asset "${command_name}" "${asset_path}" "${tmp_dir}")" || exit 1
    candidate_version="$(local_version_for_command "${command_name}" "${binary_path}" 0)"
    if [[ "$(normalize_version "${candidate_version}")" != "$(normalize_version "${latest_tag}")" ]]; then
      log_error "${tool}: 取得したbinaryのversionが対象版と一致しません"
      exit 1
    fi
    install_binary "${binary_path}" "${install_path}" || exit 1
    installed_version="$(local_version_for_command "${command_name}" "${install_path}" 0)"
    if [[ "$(normalize_version "${installed_version}")" != "$(normalize_version "${latest_tag}")" ]]; then
      log_error "${tool}: 配置後のversion検証に失敗しました"
      exit 1
    fi
    log "installed: ${install_path}"
  )
}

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

declare -A TOOL_COMMANDS=(
  [kubeseal]="kubeseal"
  [yq]="yq"
  [argocd]="argocd"
  [kubeconform]="kubeconform"
)

while [[ $# -gt 0 ]]; do
  case "$1" in
    --apply)
      APPLY=1
      shift
      ;;
    --tool)
      if [[ -z "${2:-}" || "${2:-}" == --* ]]; then
        log_error "--tool には値が必要です"
        usage >&2
        exit 1
      fi
      REQUESTED_TOOLS+=("$2")
      shift 2
      ;;
    --prefix)
      if [[ -z "${2:-}" || "${2:-}" == --* ]]; then
        log_error "--prefix には値が必要です"
        usage >&2
        exit 1
      fi
      PREFIX="$2"
      shift 2
      ;;
    --list)
      LIST_ONLY=1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      log_error "不明な引数: $1"
      usage >&2
      exit 1
      ;;
  esac
done

if [[ ${LIST_ONLY} -eq 1 ]]; then
  echo "| Tool | Repository | Command |"
  echo "|---|---|---|"
  for tool in "${TOOL_NAMES[@]}"; do
    echo "| ${tool} | ${TOOL_REPOS[${tool}]} | ${TOOL_COMMANDS[${tool}]} |"
  done
  exit 0
fi

if [[ ${#REQUESTED_TOOLS[@]} -eq 0 ]]; then
  REQUESTED_TOOLS=("${TOOL_NAMES[@]}")
fi

for tool in "${REQUESTED_TOOLS[@]}"; do
  if [[ -z "${TOOL_REPOS[${tool}]:-}" ]]; then
    log_error "未対応 tool です: ${tool}"
    exit 1
  fi
done

if [[ ${APPLY} -eq 0 ]]; then
  log "dry-run mode: 実更新するには --apply を指定してください"
else
  log "apply mode: 必要に応じて download / install / sudo を実行します"
fi

trap cleanup EXIT
CURL_CONFIG=""
create_curl_config

arch="$(detect_arch)"
log "arch: ${arch}"
log "prefix: ${PREFIX}"

overall_status=0
for tool in "${REQUESTED_TOOLS[@]}"; do
  if ! update_tool "${tool}" "${arch}"; then
    overall_status=1
  fi
done

print_summary

exit "${overall_status}"
