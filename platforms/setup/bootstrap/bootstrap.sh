#!/bin/bash

######################################################################################################################################################
# ファイル   : bootstrap.sh
# 引数       : なし
# 復帰値     : 0 （正常終了）
#            : 1 （異常終了）
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

set -euo pipefail

# setup.sh allの途中で制御機のCLIと前提ファイルを準備する。

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
SETTINGS_FILE="${REPO_ROOT}/platforms/settings/settings_secret.yml"
SETTINGS_TEMPLATE="${REPO_ROOT}/platforms/settings/settings_secret_template.yml"
ROOK_ENV_FILE="${SCRIPT_DIR}/rook-ceph-env.sh"
ASSUME_YES=0
export PATH="${HOME}/.local/bin:${PATH}"

######################################################################################################################################################
# sudo 関数
# 初回自動構築ではsettingsから標準入力でsudoへ渡し、対話入力を残さない。
######################################################################################################################################################
function sudo() {
  if [[ "${LINUX_SETUP_ORCHESTRATED:-0}" == 1 ]]; then
    python3 "${SCRIPT_DIR}/tools/local_sudo.py" "${SETTINGS_FILE}" "$@"
  else
    command sudo "$@"
  fi
}

######################################################################################################################################################
# usage 関数
# 実行モードとオプションの使い方を表示する。
# @param  なし
# @return 標準出力へヘルプを書く。
######################################################################################################################################################
function usage() {
  cat <<EOF
使用方法: $(basename "$0") [OPTIONS]

OPTIONS:
  --yes       確認プロンプトを省略して必要な導入・作成・権限補正を実行する
  -h, --help  このヘルプを表示
EOF
}

######################################################################################################################################################
# log 関数
# メッセージを通常のログに出力する。
# @param  $@ : 表示する文字列
# @return 標準出力へ書く。
######################################################################################################################################################
function log() {
  echo "[bootstrap] $*"
}

######################################################################################################################################################
# log_error 関数
# エラーメッセージを出力する。
# @param  $@ : 表示する文字列
# @return 標準エラーへ書く。
######################################################################################################################################################
function log_error() {
  echo "[bootstrap][ERROR] $*" >&2
}

######################################################################################################################################################
# require_command 関数
# 導入後に必要なコマンドが実行パス上にあることを確認する。
# @param  $1 : コマンド名
# @return 見つかれば0。見つからなければexit 1。
######################################################################################################################################################
function require_command() {
  local cmd="$1"
  if ! command -v "${cmd}" >/dev/null 2>&1; then
    log_error "必要なコマンドが見つかりません: ${cmd}"
    exit 1
  fi
}

######################################################################################################################################################
# confirm 関数
# 導入や権限修正について、--yesまたは対話の明示回答を求める。
# @param  $1 : 確認する内容
# @return 承認は0。拒否または非対話で承認指定なしは1。
######################################################################################################################################################
function confirm() {
  local message="$1"

  if [[ ${ASSUME_YES} -eq 1 ]]; then
    log "${message}: yes (--yes)"
    return 0
  fi

  if [[ ! -t 0 ]]; then
    log_error "非対話実行では確認できません: ${message}"
    log_error "自動実行する場合は --yes を指定してください"
    return 1
  fi

  local answer
  while true; do
    read -r -p "${message} [y/N]: " answer
    case "${answer}" in
      y) return 0 ;;
      n|"") return 1 ;;
      *) echo "y または n を入力してください。" ;;
    esac
  done
}

######################################################################################################################################################
# install_apt_packages 関数
# 実行環境の不足パッケージだけを確認後に導入する。
# @param  なし
# @return 全て導入済みなら何も変えない。導入拒否は停止。
######################################################################################################################################################
function install_apt_packages() {
  local -a packages=(python3 python3-yaml python3-pip python3-venv pipx curl wget jq tar openssh-client tmux)
  local -a missing=()

  for package in "${packages[@]}"; do
    if ! dpkg-query -W -f='${Status}' "${package}" 2>/dev/null | grep -q "install ok installed"; then
      missing+=("${package}")
    fi
  done

  if [[ ${#missing[@]} -eq 0 ]]; then
    log "apt パッケージは導入済みです"
    return
  fi

  if ! confirm "不足 apt パッケージをインストールしますか？ (${missing[*]})"; then
    log_error "不足 apt パッケージがあるため停止します: ${missing[*]}"
    exit 1
  fi

  sudo apt update
  sudo apt install -y "${missing[@]}"
}

######################################################################################################################################################
# detect_arch 関数
# ダウンロードするCLIの配布名にCPU種別を合わせる。
# @param  なし
# @return amd64またはarm64。未対応CPUでは停止。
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
# install_yq 関数
# 固定版のyqをSHA-256検証後に配置する。
# @param  なし
# @return 同じ版は再配置しない。取得・検証・配置失敗は停止。
######################################################################################################################################################
function install_yq() {
  local arch artifact tmp_dir expected actual latest_version sha256_column
  latest_version="$(python3 "${SCRIPT_DIR}/core/version_lock.py" get yq)"
  if [[ -z "${latest_version}" || "${latest_version}" == "latest" ]]; then
    log_error "yq の最新バージョンを取得できませんでした"
    exit 1
  fi
  if command -v yq >/dev/null 2>&1 && yq --version 2>/dev/null | grep -Fq "${latest_version}"; then
    log "yq ${latest_version} は導入済みです: $(command -v yq)"
    return 0
  fi

  arch="$(detect_arch)"
  artifact="yq_linux_${arch}"
  if ! confirm "yq ${latest_version} を /usr/local/bin/yq にインストールしますか？"; then
    log_error "yq が必要なため停止します"
    exit 1
  fi

  tmp_dir="$(mktemp -d)"
  trap 'rm -rf "${tmp_dir}"' RETURN
  wget -q "https://github.com/mikefarah/yq/releases/download/${latest_version}/${artifact}" -O "${tmp_dir}/${artifact}"
  wget -q "https://github.com/mikefarah/yq/releases/download/${latest_version}/checksums" -O "${tmp_dir}/checksums"
  wget -q "https://github.com/mikefarah/yq/releases/download/${latest_version}/checksums_hashes_order" -O "${tmp_dir}/checksums_hashes_order"
  sha256_column="$(awk '$0 == "SHA-256" { print NR + 1; exit }' "${tmp_dir}/checksums_hashes_order")"
  if [[ ! "${sha256_column}" =~ ^[0-9]+$ ]]; then
    log_error "yq ${latest_version} の checksum 列定義に SHA-256 がありません"
    exit 1
  fi
  expected="$(awk -v file="${artifact}" -v column="${sha256_column}" '$1 == file { print $column; exit }' "${tmp_dir}/checksums")"
  actual="$(sha256sum "${tmp_dir}/${artifact}" | awk '{print $1}')"
  if [[ ! "${expected}" =~ ^[0-9a-fA-F]{64}$ || "${actual}" != "${expected}" ]]; then
    log_error "yq ${latest_version} の SHA-256 検証に失敗しました"
    exit 1
  fi
  sudo install -m 0755 "${tmp_dir}/${artifact}" /usr/local/bin/yq
  rm -rf "${tmp_dir}"
  trap - RETURN
}

######################################################################################################################################################
# install_pre_commit 関数
# 固定版のpre-commitを独立したpipx環境へ導入する。
# @param  なし
# @return 既に要求版なら終了し、不一致時は再導入する。
######################################################################################################################################################
function install_pre_commit() {
  local requested
  requested="$(python3 "${SCRIPT_DIR}/core/version_lock.py" get pre_commit)"
  if command -v pre-commit >/dev/null 2>&1 && [[ "$(pre-commit --version)" == "pre-commit ${requested}" ]]; then
    return
  fi
  pipx install --force "pre-commit==${requested}"
}

######################################################################################################################################################
# install_reviewed_ansible 関数
# Ansibleとansible-coreをそれぞれ承認済みの版へそろえる。
# @param  なし
# @return pipx内の版を確認し、不一致のパッケージを更新する。
######################################################################################################################################################
function install_reviewed_ansible() {
  local requested core
  requested="$(python3 "${SCRIPT_DIR}/core/version_lock.py" get ansible)"
  core="$(python3 "${SCRIPT_DIR}/core/version_lock.py" get ansible_core)"
  if ! pipx runpip ansible show ansible 2>/dev/null | grep -Fxq "Version: ${requested}"; then
    pipx install --force --include-deps "ansible==${requested}"
  fi
  if ! pipx runpip ansible show ansible-core 2>/dev/null | grep -Fxq "Version: ${core}"; then
    pipx inject --force ansible "ansible-core==${core}"
  fi
}

######################################################################################################################################################
# install_actionlint 関数
# 固定版actionlintをchecksum照合後に展開して配置する。
# @param  なし
# @return 同じ版は再配置しない。検証失敗では展開しない。
######################################################################################################################################################
function install_actionlint() {
  local arch artifact tmp_dir expected actual latest_version
  latest_version="$(python3 "${SCRIPT_DIR}/core/version_lock.py" get actionlint)"
  if [[ ! "${latest_version}" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    log_error "actionlint の最新安定バージョンを取得できませんでした: ${latest_version}"
    exit 1
  fi
  if command -v actionlint >/dev/null 2>&1 \
    && actionlint -version 2>/dev/null | grep -Fq "${latest_version#v}"; then
    log "actionlint ${latest_version} は導入済みです: $(command -v actionlint)"
    return 0
  fi

  arch="$(detect_arch)"
  artifact="actionlint_${latest_version#v}_linux_${arch}.tar.gz"
  if ! confirm "actionlint ${latest_version} を /usr/local/bin/actionlint にインストールしますか？"; then
    log_error "品質ゲートの実行に actionlint が必要なため停止します"
    exit 1
  fi

  tmp_dir="$(mktemp -d)"
  trap 'rm -rf "${tmp_dir}"' RETURN
  wget -q "https://github.com/rhysd/actionlint/releases/download/${latest_version}/${artifact}" -O "${tmp_dir}/${artifact}"
  wget -q "https://github.com/rhysd/actionlint/releases/download/${latest_version}/actionlint_${latest_version#v}_checksums.txt" \
    -O "${tmp_dir}/checksums.txt"
  expected="$(awk -v file="${artifact}" '$2 == file || $2 == "*" file { print $1; exit }' "${tmp_dir}/checksums.txt")"
  actual="$(sha256sum "${tmp_dir}/${artifact}" | awk '{print $1}')"
  if [[ ! "${expected}" =~ ^[0-9a-fA-F]{64}$ || "${actual}" != "${expected}" ]]; then
    log_error "actionlint ${latest_version} の SHA-256 検証に失敗しました"
    exit 1
  fi
  tar -xzf "${tmp_dir}/${artifact}" -C "${tmp_dir}" actionlint
  sudo install -m 0755 "${tmp_dir}/actionlint" /usr/local/bin/actionlint
  rm -rf "${tmp_dir}"
  trap - RETURN
  actionlint -version
}

######################################################################################################################################################
# apply_reviewed_versions 関数
# 設定ファイルの版項目を版ロックに合わせる。
# @param  なし
# @note   SETTINGS_FILEを参照
# @return version_lock.pyの終了状態
######################################################################################################################################################
function apply_reviewed_versions() {
  python3 "${SCRIPT_DIR}/core/version_lock.py" apply "${SETTINGS_FILE}"
}

######################################################################################################################################################
# install_kubeseal 関数
# 設定に固定されたkubesealをSHA-256照合後に導入する。
# @param  なし
# @return 同じ版は再配置しない。不正な版指定・検証失敗は停止。
######################################################################################################################################################
function install_kubeseal() {
  local arch artifact tmp_dir expected actual requested_version
  requested_version="$(awk '/^[[:space:]]+kubeseal:[[:space:]]*/ { print $2; exit }' "${SETTINGS_FILE}")"
  if [[ ! "${requested_version}" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    log_error "versions.kubeseal は vX.Y.Z の固定版にしてください: ${requested_version}"
    exit 1
  fi
  if command -v kubeseal >/dev/null 2>&1 && kubeseal --version 2>/dev/null | grep -Fq "${requested_version#v}"; then
    log "kubeseal ${requested_version} は導入済みです: $(command -v kubeseal)"
    return 0
  fi

  arch="$(detect_arch)"
  artifact="kubeseal-${requested_version#v}-linux-${arch}.tar.gz"
  if ! confirm "kubeseal ${requested_version} を /usr/local/bin/kubeseal にインストールしますか？"; then
    log_error "kubeseal が必要なため停止します"
    exit 1
  fi

  tmp_dir="$(mktemp -d)"
  trap 'rm -rf "${tmp_dir}"' RETURN
  wget -q "https://github.com/bitnami-labs/sealed-secrets/releases/download/${requested_version}/${artifact}" -O "${tmp_dir}/${artifact}"
  wget -q "https://github.com/bitnami-labs/sealed-secrets/releases/download/${requested_version}/sealed-secrets_${requested_version#v}_checksums.txt" \
    -O "${tmp_dir}/checksums.txt"
  expected="$(awk -v file="${artifact}" '$2 == file || $2 == "*" file { print $1; exit }' "${tmp_dir}/checksums.txt")"
  actual="$(sha256sum "${tmp_dir}/${artifact}" | awk '{print $1}')"
  if [[ ! "${expected}" =~ ^[0-9a-fA-F]{64}$ || "${actual}" != "${expected}" ]]; then
    log_error "kubeseal ${requested_version} の SHA-256 検証に失敗しました"
    exit 1
  fi
  tar -xzf "${tmp_dir}/${artifact}" -C "${tmp_dir}" kubeseal
  sudo install -m 0755 "${tmp_dir}/kubeseal" /usr/local/bin/kubeseal
  rm -rf "${tmp_dir}"
  trap - RETURN
}

######################################################################################################################################################
# prepare_settings_file 関数
# 既存設定の値を保ち、未作成時だけテンプレートから用意する。
# @param  なし
# @return 設定ファイルを権限600にする。確認拒否時は停止。
######################################################################################################################################################
function prepare_settings_file() {
  if [[ -f "${SETTINGS_FILE}" ]]; then
    local settings_perm
    settings_perm=$(stat -c '%a' "${SETTINGS_FILE}" 2>/dev/null || stat -f '%Lp' "${SETTINGS_FILE}" 2>/dev/null || echo "")
    if [[ -n "${settings_perm}" && "${settings_perm}" != "600" ]]; then
      if confirm "settings_secret.yml の権限を 600 に補正しますか？ (現在: ${settings_perm})"; then
        chmod 600 "${SETTINGS_FILE}"
      else
        log_error "settings_secret.yml の権限が安全ではないため停止します"
        exit 1
      fi
    fi
    log "settings_secret.yml は作成済みです"
    return
  fi

  if [[ ! -f "${SETTINGS_TEMPLATE}" ]]; then
    log_error "settings_secret_template.yml が見つかりません: ${SETTINGS_TEMPLATE}"
    exit 1
  fi

  if ! confirm "settings_secret.yml をテンプレートから作成しますか？"; then
    log_error "settings_secret.yml が必要なため停止します"
    exit 1
  fi

  cp "${SETTINGS_TEMPLATE}" "${SETTINGS_FILE}"
  chmod 600 "${SETTINGS_FILE}"
  log "settings_secret.yml をテンプレートから作成しました: ${SETTINGS_FILE}"
  log "この後、プレースホルダーを実値に編集してください"
}

######################################################################################################################################################
# normalize_secret_permissions 関数
# Rook接続情報が既にあれば権限600を確認・補正する。
# @param  なし
# @return 未作成時は案内だけを出す。危険な権限の修正拒否は停止。
######################################################################################################################################################
function normalize_secret_permissions() {
  if [[ -f "${ROOK_ENV_FILE}" ]]; then
    local rook_env_perm
    rook_env_perm=$(stat -c '%a' "${ROOK_ENV_FILE}" 2>/dev/null || stat -f '%Lp' "${ROOK_ENV_FILE}" 2>/dev/null || echo "")
    if [[ -n "${rook_env_perm}" && "${rook_env_perm}" != "600" ]]; then
      if confirm "rook-ceph-env.sh の権限を 600 に補正しますか？ (現在: ${rook_env_perm})"; then
        chmod 600 "${ROOK_ENV_FILE}"
      else
        log_error "rook-ceph-env.sh の権限が安全ではないため停止します"
        exit 1
      fi
    fi
    log "rook-ceph-env.sh は作成済みです"
  else
    log "rook-ceph-env.sh は未作成です"
  fi

  log "Argo CD uses public HTTPS; no repository credential required"
}

######################################################################################################################################################
# print_versions 関数
# 構築で使うCLIが導入済みか調べ、実行パスを表示する。
# @param  なし
# @return 必須コマンドが一つでもなければ停止。
######################################################################################################################################################
function print_versions() {
  log "導入コマンド確認"
  for cmd in bash python3 yq jq kubeseal ansible ansible-playbook ansible-inventory ssh curl wget tmux pipx pre-commit; do
    require_command "${cmd}"
    echo "OK ${cmd}: $(command -v "${cmd}")"
  done
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --yes)
      ASSUME_YES=1
      shift
      ;;
    --resolve-latest)
      log_error "採用版の変更はversions.lock.jsonをレビューしてください"
      exit 1
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      log_error "不明な引数: $1"
      usage
      exit 1
      ;;
  esac
done

if [[ "${EUID}" -eq 0 ]]; then
  log_error "root ではなく、sudo 可能な通常ユーザーで実行してください"
  exit 1
fi

install_apt_packages
prepare_settings_file
install_yq
apply_reviewed_versions

install_kubeseal
install_pre_commit
install_reviewed_ansible
install_actionlint
normalize_secret_permissions
print_versions

if [[ -f "${SETTINGS_FILE}" ]] && ! grep -q "ご自分の環境に合わせてください。" "${SETTINGS_FILE}"; then
  if ! yq eval --output-format=json '.' "${SETTINGS_FILE}" \
    | python3 "${SCRIPT_DIR}/validate/validate_settings.py" --allow-unreviewed; then
    log_error "settings_secret.yml を最新 template と比較し、不足項目または不正値を修正してください"
    exit 1
  fi
  python3 "${SCRIPT_DIR}/bootstrap/render_environment.py" "${SETTINGS_FILE}"
  log "環境マニフェストを生成しました。差分を確認して commit / push してから setup.sh を実行してください"
fi

log "bootstrap 完了"
log "版の互換性は資材のversions.lock.jsonと照合します。setup.sh allが残りの処理を続けます"
