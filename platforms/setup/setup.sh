#!/bin/bash
######################################################################################################################################################
# ファイル   : setup.sh
# 引数       : MODE [OPTIONS]
# 復帰値     : 0 （正常終了）
#            : 1 （異常終了）
#            : 2 （引数の指定順序が不正）
#            : 10（異常終了）
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
# shellcheck disable=SC2034

set -euo pipefail

# setup.sh のglobalはsource先のlib/*.shから参照される。
# ShellCheckはsource先からの間接参照を追跡できないため、未使用判定だけを抑止する。

# setup.sh は環境構築の入口として実行順序だけを制御し、実処理は lib/*.sh に分離する。

#*****************************************************************************************************************************************************
# 定数エリア
#*****************************************************************************************************************************************************
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../.." && pwd)"
SETTINGS_FILE="${REPO_ROOT}/platforms/settings/settings_secret.yml"
ROOK_ENV_FILE="${SCRIPT_DIR}/rook-ceph-env.sh"
INVENTORY_SCRIPT="${SCRIPT_DIR}/inventory.sh"
SITE_YML="${SCRIPT_DIR}/site.yml"
LOG_DIR="${SCRIPT_DIR}/logs"
LOG_FILE="${LOG_DIR}/setup_$(date '+%Y%m%d_%H%M%S').log"
CURRENT_USER="${USER:-$(id -un)}"
ANSIBLE_LOCAL_TEMP="${ANSIBLE_LOCAL_TEMP:-/tmp/ansible-${CURRENT_USER}/tmp}"
export ANSIBLE_LOCAL_TEMP
ANSIBLE_CONFIG="${ANSIBLE_CONFIG:-${SCRIPT_DIR}/ansible.cfg}"
export ANSIBLE_CONFIG

#*****************************************************************************************************************************************************
# 変数エリア
#*****************************************************************************************************************************************************
MODE=""
DRY_RUN=0
SKIP_MANUAL=0
PRECHECK=0
ASSUME_YES=0
PUBLISH_RELEASE=auto
ANSIBLE_TAGS=""
ANSIBLE_START_AT=""
ANSIBLE_LIMIT=""

#*****************************************************************************************************************************************************
# 共通ライブラリ
#*****************************************************************************************************************************************************
# shellcheck source=platforms/setup/lib/logging.sh
source "${SCRIPT_DIR}/lib/logging.sh"
# shellcheck source=platforms/setup/lib/confirm.sh
source "${SCRIPT_DIR}/lib/confirm.sh"
# shellcheck source=platforms/setup/lib/validation.sh
source "${SCRIPT_DIR}/lib/validation.sh"
# shellcheck source=platforms/setup/lib/inventory_checks.sh
source "${SCRIPT_DIR}/lib/inventory_checks.sh"
# shellcheck source=platforms/setup/lib/ansible_runner.sh
source "${SCRIPT_DIR}/lib/ansible_runner.sh"

######################################################################################################################################################
# usage 関数
# 実行モードとオプションの使い方を表示する。
# @param  なし
# @return なし
######################################################################################################################################################
function usage() {
  cat <<EOF
使用方法: $(basename "$0") MODE [OPTIONS]

MODE:
  all            全ステップを実行
  apps           DB、Homepage、Navidrome、Grafana、Minecraftを初期設定し、公開前に確認
  boundary-check 公開対象4件の疎通と管理サービスへの通信拒否を確認
  publish        復元検査、確認試験、最後の確認後にWeb4件とゲームを公開
  publish --approved-external --external-access FILE  外部からゲームの応答も確認
  publish --test-minutes 15  時間を限って公開し、workerと制御機で自動閉鎖
  finish-settings 本公開の成功後に構築用認証だけを回収
  restore-settings 構築用認証だけを標準入力から復帰
  refresh-gateway --gateway-mac MAC  交換後のゲートウェイを照合して通信制限を更新
  publish-rehearsal 公開直前まで練習し、差分を所有者限定で保存（公開しない）
  unpublish      ゲームの外部通信とCloudflareを停止し、停止状態をGitへ反映
  sync-repository リポジトリを作り直した後、9台の資材を同じmainへ合わせ直す
  operations     外部バックアップ、復元検査、版の提案用PATの登録、定期運用を初期設定
  backup-minecraft 稼働中のMinecraftを暗号化して退避（7日保持）
  backup         DB・PVC・etcd・復号鍵を外部保存（--fullでVMも保存）
  recover-backup 中断したバックアップの停止状態と自動同期を復帰
  apply-settings 入場者追加・通知・保管数などの通常設定変更を反映
  upgrade        承認commitの版を退避・復元確認後に順番に適用
  update-containerd containerdの更新にはupgradeを使用
  update-reboots 更新後のpve-04・05の再起動待ちを確認して実行
  restore-verify --runで指定した世代を隔離環境へ復元して検査
  restore-apps   --runで指定した世代のアプリデータを確認後に本番PVCへ復元
  cleanup-restore --runで指定した復元検査環境を確認後に削除
  cleanup-retired-backups 作り直し後、旧クラスタの外部保存先を確認して削除
  prune-backups  保管数を超えた外部バックアップを確認後に削除
  cleanup-initial 初回退避を外部の復元検査後、確認して削除
  cleanup-resource --runで指定した資源更新のローカル退避を確認して削除
  rotate-passwords 設定のパスワード変更を9台とアプリへ反映
  reboot-vms     VMを1台ずつ再起動し、Readyとhealthを確認
  confirmation-weekly [--report-only] 週次確認または保存済みCSVの再登録
  minecraft-maintenance TASK [確認文] BlueMapとPVCの緊急保守
  ai-review enable|disable AI受付の有効化と無効化
  confirmation-test --plan 項目別の入口と未確認の理由を表示
  confirmation-test --screen-result 番号 OK/NG 人が確認した画面の合否を記録
  confirmation-test --group GROUP --phase PHASE --output PATH まとまり別に確認
  restore-monthly 新しい世代を隔離して復元し、確認済みの検査コピーだけを回収
  security-inventory image/chart/plugin/OSの稼働版を記録
  incident-isolate 信頼できるpve-01～03で3VMを隔離（誤操作の復帰は--release）
  controller-start pve-01で停止理由を確認後、101を一度だけ起動
  controller-hold / controller-release 101の保守を開始・終了
  controller-move / controller-return pve-02・03で101を移設・戻す
  security-review 公式告知の修正期限と対応状況を記録
  health         9台、Kubernetes、Ceph、アプリの状態を確認
  resource-baseline 現在の資源ワールドを外部へ初期状態として保存
  refresh-resource 資源ワールドだけを確認後に保存済みの初期状態へ戻す
  minecraft-start Minecraftを開始し、停止前の自動同期を復元
  minecraft-stop Minecraftを停止し、再開まで自動同期を一時停止
  common         全ノードへ共通ミドルウェアをインストール
  update         全ノードを 1 台ずつ更新し、必要な再起動と復帰確認を実行
  control-plane  コントロールプレーン初期化・アプリデプロイ
  secrets        Argo CD / sealed-secrets 準備とパスワード類のクラスター反映を実行
  workers        ワーカーノードを k8s クラスタへ参加
  node-config    全ノードの crontab / logrotate 設定
  collect-keys --settings PATH --destination PATH [--rebuild-state PATH] 保存先直下の9台のフォルダへ回収
  teardown --settings PATH --keys PATH --state PATH 作業PCから承認後に6台を構築前へ戻す
  proxmox-inspect 構築前にpve-01〜03の機器、disk、空き容量、既存VMを読み取り調査
  proxmox        pve-01で実行し、SSH鍵、共通設定、クラスタ、Ceph、Kubernetes VMを構築
  ssh-keys       全サーバーのSSH鍵を作り直す（ssh-keys: 物理サーバー、ssh-keys vm: Kubernetes VMと引き継ぎ、ssh-keys saved: PCへ保存した秘密鍵の削除）

OPTIONS:
  --minecraft-config TARGET appsで設定だけを再適用（all/server/bluemap/geysermc/luckperms/chunky/lunachat）
  --dry-run            Ansible を --check モードで実行（変更なし）
  --precheck           構築資材・サービスを変更せず、設定 / Git / SSH / sudo / k8s node OS・architecture を確認して終了
  --yes                allの本実行確認を省略（データ削除とpve-04・05の再起動には使えない）
  --no-publish         この実行の GreetMate Release workflow 起動を抑止
  --publish, --release all 完了後の GreetMate GitHub Release 登録 workflow 起動を強制
  --skip-manual        Rook環境ファイルの事前確認だけを省略（Rook処理は省略しない）
  --tags TAGS          ansible-playbook --tags に渡す
  --start-at TASK      ansible-playbook --start-at-task に渡す
  --limit PATTERN      ansible-playbook --limit に渡す（特定ノードのみ実行）
  -h, --help           このヘルプを表示

NOTE:
  all の本実行完了後、github.dispatch_build_release=true の場合のみ GreetMate JAR の GitHub Release 登録 workflow を起動します。
  all --publish を指定した場合は github.dispatch_build_release に関係なく workflow を起動します。
  Release workflow の起動は all 正常完了後の1箇所だけです。
  all --no-publish は github.dispatch_build_release=true でも起動を抑止します。
  control-plane / secrets モードでは Release workflow を起動しません。
  deploy_to_servers=false で起動するため、Minecraft サーバーへの deploy は実行しません。
EOF
}

######################################################################################################################################################
# require_option_value 関数
# 値が必要なオプションの指定漏れを検出する。
# @param  $1 : オプション名
# @param  $2 : オプション値
# @return なし
# @error  値が空、または次のオプションに見える場合は exit 1
# @note   set -u による分かりにくい異常終了を避けるため、引数パース時に明示チェックする。
######################################################################################################################################################
function require_option_value() {
  local option="$1"
  local value="${2:-}"
  if [[ -z "${value}" || "${value}" == --* ]]; then
    echo "${option} には値が必要です。" >&2
    usage
    exit 1
  fi
}

######################################################################################################################################################
# publish_greetmate_release 関数
# GreetMateの公開ワークフローを起動する。
# @param  なし
# @return 0 : 正常終了または対象外
# @return 1 : API参照・起動要求の失敗
# @error  GitHub workflow API 参照 / dispatch 失敗時 return 1
# @note setup.sh all完了後にGreetMate JARのビルドと成果物の転送を起動する。
# @note 同じworkflowでGitHub Releaseを作成する。
######################################################################################################################################################
function publish_greetmate_release() {
  if [[ "${MODE}" != "all" ]]; then
    return 0
  fi

  if [[ ${DRY_RUN} -eq 1 ]]; then
    log "GreetMate Release workflow dispatch をスキップします（--dry-run 指定）"
    return 0
  fi

  if [[ "${PUBLISH_RELEASE}" == "0" ]]; then
    log "GreetMate Release workflow dispatch をスキップします（--no-publish 指定）"
    return 0
  fi

  local dispatch_build_release
  dispatch_build_release=$(yq eval '.github.dispatch_build_release // false' "${SETTINGS_FILE}")
  if [[ "${PUBLISH_RELEASE}" == "auto" && "${dispatch_build_release}" != "true" ]]; then
    log "GreetMate Release workflow dispatch をスキップします（github.dispatch_build_release=false）"
    return 0
  fi

  local github_enabled owner repo token workflow_id workflow_ref
  github_enabled=$(yq eval '.github.enabled // false' "${SETTINGS_FILE}")
  owner=$(yq eval '.github.owner // ""' "${SETTINGS_FILE}")
  repo=$(yq eval '.github.repo // ""' "${SETTINGS_FILE}")
  token=$(yq eval '.github.token // ""' "${SETTINGS_FILE}")
  workflow_id=$(yq eval '.github.build_release_workflow // "build-release.yml"' "${SETTINGS_FILE}")
  workflow_ref=$(yq eval '.github.build_release_ref // "main"' "${SETTINGS_FILE}")

  if [[ "${PUBLISH_RELEASE}" == "auto" && "${github_enabled}" != "true" ]]; then
    log "GreetMate Release workflow dispatch をスキップします（github.enabled=false）"
    return 0
  fi

  if [[ -z "${owner}" || "${owner}" == "null" || -z "${repo}" || "${repo}" == "null" || -z "${token}" || "${token}" == "null" ]]; then
    log_error "GreetMate Release workflow dispatch には settings_secret.yml の github.owner / github.repo / github.token が必要です。"
    log_error "token 文字列はログやチャットへ貼らないでください。"
    return 1
  fi

  log "GreetMate JAR の GitHub Release 登録 workflow を起動します"
  log "workflow: ${workflow_id}, ref: ${workflow_ref}, deploy_to_servers=false（deploy は実行しません）"

  if [[ ! "${token}" =~ ^[A-Za-z0-9_.-]+$ ]]; then
    log_error "GitHub token format is invalid; value suppressed"
    return 1
  fi

  local curl_config=""
  local previous_exit_trap previous_int_trap previous_term_trap
  previous_exit_trap=$(trap -p EXIT || true)
  previous_int_trap=$(trap -p INT || true)
  previous_term_trap=$(trap -p TERM || true)

  ####################################################################################################################################################
  # cleanup_greetmate_release_curl_config 関数
  # Release起動に使った認証ファイルを削除する。
  # @param  なし
  # @return 一時ファイルのパスを空にする。
  ####################################################################################################################################################
  function cleanup_greetmate_release_curl_config() {
    if [[ -n "${curl_config:-}" ]]; then
      rm -f "${curl_config}"
      curl_config=""
    fi
  }

  ####################################################################################################################################################
  # restore_greetmate_release_traps 関数
  # 一時認証情報を片付け、呼び出し元の終了時処理を戻す。
  # @param  なし
  # @return EXIT・INT・TERMのtrapを保存状態へ戻す。
  ####################################################################################################################################################
  function restore_greetmate_release_traps() {
    cleanup_greetmate_release_curl_config
    if [[ -n "${previous_exit_trap}" ]]; then
      eval "${previous_exit_trap}"
    else
      trap - EXIT
    fi
    if [[ -n "${previous_int_trap}" ]]; then
      eval "${previous_int_trap}"
    else
      trap - INT
    fi
    if [[ -n "${previous_term_trap}" ]]; then
      eval "${previous_term_trap}"
    else
      trap - TERM
    fi
  }

  ####################################################################################################################################################
  # abort_greetmate_release_dispatch 関数
  # 中断時にtrapの再帰を止め、認証情報を削除して終了する。
  # @param  $1 : 終了コード
  # @return 指定コードで終了し、呼び出し元へ戻らない。
  ####################################################################################################################################################
  function abort_greetmate_release_dispatch() {
    local rc="$1"
    trap - EXIT INT TERM
    cleanup_greetmate_release_curl_config
    exit "${rc}"
  }

  ####################################################################################################################################################
  # greetmate_release_status_hint 関数
  # APIの応答から認証・権限・接続の確認箇所を示す。
  # @param  $1 : HTTP状態コード
  # @return 秘密を含まない原因候補の説明
  ####################################################################################################################################################
  function greetmate_release_status_hint() {
    case "$1" in
      401) echo "token が無効、期限切れ、または認証形式が不正です。" ;;
      403) echo "token の repository 権限不足、SSO 未承認、rate limit などの可能性があります。" ;;
      404) echo "workflow が存在しない、repository access 不足、または github.owner / github.repo の誤りです。" ;;
      000) echo "network / DNS / TLS / curl 実行に失敗しました。" ;;
      *) echo "GitHub API が想定外の status を返しました。" ;;
    esac
  }

  trap 'abort_greetmate_release_dispatch 1' EXIT
  trap 'abort_greetmate_release_dispatch 130' INT
  trap 'abort_greetmate_release_dispatch 143' TERM

  curl_config="$(mktemp)"
  chmod 600 "${curl_config}"
  {
    printf '%s\n' 'silent'
    printf '%s\n' 'show-error'
    printf '%s\n' 'location'
    printf '%s\n' 'output = /dev/null'
    printf '%s\n' 'write-out = "%{http_code}"'
    printf '%s\n' 'header = "Accept: application/vnd.github+json"'
    printf '%s\n' 'header = "Content-Type: application/json"'
    printf '%s\n' "header = \"Authorization: Bearer ${token}\""
    printf '%s\n' 'header = "X-GitHub-Api-Version: 2022-11-28"'
  } > "${curl_config}"

  local workflow_url status
  workflow_url="https://api.github.com/repos/${owner}/${repo}/actions/workflows/${workflow_id}"

  status=$(curl --config "${curl_config}" "${workflow_url}" 2>/dev/null || true)
  status="${status:-000}"
  if [[ "${status}" != "200" ]]; then
    log_error "GreetMate Release workflow の参照に失敗しました。$(greetmate_release_status_hint "${status}") status=${status}"
    log_error "github.dispatch_build_release=true または --publish の場合は対象 repository の Actions: Read 権限が必要です。"
    log_error "settings_secret.yml の github.owner / github.repo / github.token と token の repository access を確認してください。"
    log_error "token 文字列はログやチャットへ貼らないでください。"
    restore_greetmate_release_traps
    return 1
  fi

  local body
  body=$(printf '{"ref":"%s","inputs":{"deploy_to_servers":"false"}}' "${workflow_ref}")
  status=$(curl --config "${curl_config}" -X POST "${workflow_url}/dispatches" -d "${body}" 2>/dev/null || true)
  status="${status:-000}"
  case "${status}" in
    200|201|202|204) ;;
    *)
      log_error "GreetMate Release workflow dispatch に失敗しました。$(greetmate_release_status_hint "${status}") status=${status}"
      log_error "github.dispatch_build_release=true または --publish の場合は対象 repository の Actions: Read and write 権限が必要です。"
      log_error "settings_secret.yml の github.owner / github.repo / github.token と token の repository access を確認してください。"
      log_error "token 文字列はログやチャットへ貼らないでください。"
      restore_greetmate_release_traps
      return 1
      ;;
  esac

  restore_greetmate_release_traps
  log "GreetMate Release workflow dispatch 完了"
  log "実行状況は GitHub Actions の workflow runs で確認してください。"
}

######################################################################################################################################################
# capture_runtime_images 関数
# 本実行の構築後にアプリの実際のimage digestを記録する。
# @param  なし
# @note   MODE、DRY_RUNを参照
# @return dry-runと対象外モードでは何もせず、採取失敗は非0。
######################################################################################################################################################
function capture_runtime_images() {
  if [[ ${DRY_RUN} -eq 1 || ( "${MODE}" != "all" && "${MODE}" != "control-plane" ) ]]; then
    return 0
  fi
  log "APL runtime image digest を記録します"
  bash "${SCRIPT_DIR}/tools/capture-runtime-images.sh" | tee -a "${LOG_FILE}"
}

######################################################################################################################################################
# capture_build_evidence 関数
# 全構築の完了前にnode・Pod・Argo CDの健全性と証跡を確認する。
# @param  なし
# @note   MODE、DRY_RUNを参照
# @return allの本実行時だけ採取し、検査失敗は非0。
######################################################################################################################################################
function capture_build_evidence() {
  if [[ ${DRY_RUN} -eq 1 || "${MODE}" != "all" ]]; then
    return 0
  fi
  log "構築完了証跡を採取し、node / Pod / Argo CD Application の正常性を検証します"
  bash "${SCRIPT_DIR}/tools/capture-build-evidence.sh" | tee -a "${LOG_FILE}"
}

######################################################################################################################################################
# main 関数
# 指定したモードに従って事前確認と構築を進める。
# @param  $@ : MODE [OPTIONS]
# @return なし
# @note   source 時は実行せず、検証スクリプトから関数単体を呼び出せるようにする。
######################################################################################################################################################
function main() {
  if [[ -n "${RSTEP:-}" ]]; then
    echo 'RSTEPは使えません。記録のある処理は同じ入口で再実行し、updateとreboot-vmsの中断は--resumeで再開してください。' >&2
    exit 2
  fi
  local argument
  for argument in "$@"; do
    case "$argument" in
      STEP[0-9]*|RSTEP=*|--skip-snapshot)
        echo 'STEP指定と--skip-snapshotは使えません。同じ入口で再実行し、updateとreboot-vmsの中断は--resumeで再開してください。' >&2
        exit 2
        ;;
    esac
  done
  #***************************************************************************************************************************************************
  # 引数パース
  #***************************************************************************************************************************************************
  if [[ $# -eq 0 ]]; then
    usage
    exit 1
  fi

  case "$1" in
    incident-isolate|controller-start|controller-move|controller-return|controller-hold|controller-release)
      exec python3 -B /var/lib/linux-setup/incident_isolation.py "$@"
      ;;
  esac
  if [[ -f /var/lib/linux-recovery/recovery_guest.py ]]; then
    python3 "${SCRIPT_DIR}/maintenance/recovery_guest.py" gate "$@"
  fi
  if [[ "$1" == "collect-keys" ]]; then
    shift
    exec python3 "${SCRIPT_DIR}/tools/collect_keys.py" "$@"
  fi
  if [[ "$1" == "security-review" ]]; then
    shift
    exec python3 "${SCRIPT_DIR}/security/security_review.py" "$@"
  fi
  if [[ "$1" == "teardown" ]]; then
    shift
    exec python3 "${SCRIPT_DIR}/teardown/teardown.py" "$@"
  fi
  # Kubernetes構築前のpve-01で実行するため、以降の前提確認とは分ける
  if [[ "$1" == "proxmox-inspect" ]]; then
    shift
    exec python3 "${SCRIPT_DIR}/bootstrap/physical_inventory.py" "${SETTINGS_FILE}" "$@"
  fi
  if [[ "$1" == "ssh-keys" ]]; then
    shift
    exec python3 "${SCRIPT_DIR}/security/ssh_keys.py" "${SETTINGS_FILE}" "$@"
  fi
  if [[ "$1" == "finish-settings" || "$1" == "restore-settings" ]]; then
    exec python3 "${SCRIPT_DIR}/security/settings_lifecycle.py" "$@"
  fi
  if [[ "$1" == "publish" || "$1" == "publish-rehearsal" || "$1" == "unpublish" || "$1" == "refresh-gateway" || "$1" == "boundary-check" ]]; then
    exec python3 "${SCRIPT_DIR}/network/publication.py" "$@"
  fi
  if [[ "$1" == "confirmation-weekly" && "${2:-}" == "--scheduled" ]]; then
    exec python3 "${SCRIPT_DIR}/maintenance/weekly.py" "$@"
  fi
  if [[ "$1" == "confirmation-weekly" || "$1" == "ai-review" ]]; then
    exec python3 "${SCRIPT_DIR}/confirmation/run/confirmation_production.py" "$@"
  fi
  if [[ "$1" == "minecraft-maintenance" ]]; then
    shift
    exec timeout 45m bash "${SCRIPT_DIR}/tools/minecraft-maintenance.sh" "$@"
  fi
  if [[ "$1" == "confirmation-test" ]]; then
    shift
    exec python3 "${SCRIPT_DIR}/confirmation/run/confirmation_suite.py" "$@"
  fi
  if [[ "$1" == "apps" ]]; then
    shift
    exec python3 "${SCRIPT_DIR}/apps.py" "$@"
  fi
  if [[ "$1" == "refresh-bedrock" ]]; then
    shift
    [[ $# -eq 0 ]] || { echo 'refresh-bedrockに追加の引数は指定できません' >&2; exit 1; }
    exec python3 "${SCRIPT_DIR}/game/minecraft/bedrock_address.py"
  fi
  if [[ "$1" == "upgrade" || "$1" == "restore-monthly" || "$1" == "security-inventory" || "$1" == "reboot-vms" || "$1" == "update-containerd" || "$1" == "recover-backup" || "$1" == "update-reboots" || "$1" == "apply-settings" || "$1" == "operations" || "$1" == "backup" || "$1" == "backup-minecraft" || "$1" == "restore-verify" || "$1" == "restore-apps" || "$1" == "cleanup-restore" || "$1" == "cleanup-retired-backups" || "$1" == "prune-backups" || "$1" == "cleanup-initial" || "$1" == "cleanup-resource" || "$1" == "rotate-passwords" || "$1" == "update" || "$1" == "health" || "$1" == "resource-baseline" || "$1" == "refresh-resource" || "$1" == "minecraft-start" || "$1" == "minecraft-stop" ]]; then
    exec python3 "${SCRIPT_DIR}/operations.py" "$@"
  fi
  if [[ "$1" == "sync-repository" ]]; then
    shift
    exec python3 "${SCRIPT_DIR}/maintenance/sync_repository.py" "$@"
  fi
  if [[ "$1" == "proxmox" ]]; then
    shift
    if [[ "$(hostname -s)" != pve-01 || "$(id -u)" != 0 ]]; then
      echo 'pve-01のrootで実行してください。' >&2
      exit 1
    fi
    [[ -f "${SETTINGS_FILE}" ]] || { echo 'settings_secret.ymlを記入してください。' >&2; exit 1; }
    python3 "${SCRIPT_DIR}/teardown/host_baseline.py" capture --user pve-01
    if ! python3 -c 'import yaml' >/dev/null 2>&1; then
      # 新しいProxmoxの有償配布元を使わず、Pythonの実行に必要なものを準備する。
      # shellcheck disable=SC1091
      source /etc/os-release
      [[ "${ID}" == debian && "${VERSION_CODENAME}" == trixie ]] || exit 1
      cat > /etc/apt/sources.list.d/proxmox.sources <<'SOURCES'
Types: deb
URIs: http://download.proxmox.com/debian/pve
Suites: trixie
Components: pve-no-subscription
Signed-By: /usr/share/keyrings/proxmox-archive-keyring.gpg
SOURCES
      for source_file in /etc/apt/sources.list.d/pve-enterprise.sources /etc/apt/sources.list.d/ceph.sources; do
        if [[ -f "${source_file}" ]] && grep -q 'enterprise.proxmox.com' "${source_file}"; then
          sed -i '/^Enabled:/d' "${source_file}"
          printf '\nEnabled: no\n' >> "${source_file}"
        fi
      done
      apt-get update -qq >/dev/null 2>&1 || { echo '配布元の更新に失敗しました。' >&2; exit 1; }
      DEBIAN_FRONTEND=noninteractive apt-get install -y -qq python3-yaml git >/dev/null 2>&1 || exit 1
    fi
    exec python3 "${SCRIPT_DIR}/proxmox.py" "${SETTINGS_FILE}" "$@"
  fi

  if [[ "$1" == all && "${LINUX_SETUP_ORCHESTRATED:-0}" != 1 ]]; then
    local automatic=1 option
    for option in "${@:2}"; do
      case "${option}" in
        --yes|--publish|--release|--no-publish) ;;
        *) automatic=0 ;;
      esac
    done
    if [[ ${automatic} -eq 1 ]]; then
      exec python3 "${SCRIPT_DIR}/orchestrate.py" "$@"
    fi
  fi

  while [[ $# -gt 0 ]]; do
    case "$1" in
      all|common|control-plane|secrets|workers|node-config)
        if [[ -n "${MODE}" ]]; then
          echo "MODE は 1 つだけ指定してください: 既存=${MODE}, 追加=$1" >&2
          usage
          exit 1
        fi
        MODE="$1"
        shift
        ;;
      update)
        echo "更新は setup.sh update [--scheduled|--resume] の順で指定してください。先頭のオプションは使えません。" >&2
        exit 2
        ;;
      --precheck)
        PRECHECK=1
        shift
        ;;
      --yes)
        ASSUME_YES=1
        shift
        ;;
      --publish|--release)
        PUBLISH_RELEASE=1
        shift
        ;;
      --no-publish)
        PUBLISH_RELEASE=0
        shift
        ;;
      --dry-run)
        DRY_RUN=1
        shift
        ;;
      --skip-manual)
        SKIP_MANUAL=1
        shift
        ;;
      --tags)
        require_option_value "$1" "${2:-}"
        ANSIBLE_TAGS="$2"
        shift 2
        ;;
      --start-at)
        require_option_value "$1" "${2:-}"
        ANSIBLE_START_AT="$2"
        shift 2
        ;;
      --limit)
        require_option_value "$1" "${2:-}"
        ANSIBLE_LIMIT="$2"
        shift 2
        ;;
      -h|--help)
        usage
        exit 0
        ;;
      *)
        echo "不明な引数: $1" >&2
        usage
        exit 1
        ;;
    esac
  done

  #***************************************************************************************************************************************************
  # メイン処理
  #***************************************************************************************************************************************************
  mkdir -p "${LOG_DIR}"
  if [[ "${LINUX_SETUP_ORCHESTRATED:-0}" == 1 ]]; then
    # 外側の実行器だけが手順名と成否を記録し、生のAnsible出力は保存しない。
    LOG_FILE=/dev/null
  fi
  log "====== setup.sh 開始 MODE=${MODE} ======"

  if [[ -z "${MODE}" && ${PRECHECK} -eq 1 ]]; then
    MODE="all"
    log "--precheck のため MODE=all として前提確認します"
  fi

  if [[ -z "${MODE}" ]]; then
    log_error "MODE が未指定です。all / common / control-plane / secrets / workers / node-config のいずれかを指定してください。"
    usage
    exit 1
  fi

  local receipt_path=""
  if [[ ${PRECHECK} -eq 1 ]]; then
    receipt_path=$(python3 "${SCRIPT_DIR}/core/operation_receipts.py" start "${HOME}/.local/state/linux-setup/receipts") || true
  fi

  ####################################################################################################################################################
  # checked_precondition 関数
  # 前提確認の失敗はそのまま停止させ、成功後の記録だけを成否から分離する。
  ####################################################################################################################################################
  function checked_precondition() {
    "$1"
    if [[ -n "${receipt_path}" ]]; then
      python3 "${SCRIPT_DIR}/core/operation_receipts.py" check "${receipt_path}" "$1" || echo '確認試験用記録だけの保存に失敗しました。' >&2
    fi
  }
  checked_precondition check_prerequisites
  checked_precondition check_not_root
  checked_precondition check_settings
  checked_precondition check_git_checkout
  checked_precondition check_roles
  checked_precondition check_inventory
  checked_precondition check_ssh
  checked_precondition check_appnotice
  checked_precondition check_github_api_permissions

  if [[ ${PRECHECK} -eq 1 ]]; then
    checked_precondition check_build_dependency_connectivity
    if [[ "${MODE}" == "all" || "${MODE}" == "control-plane" ]]; then
      checked_precondition check_argocd_key
      checked_precondition check_rook_env
    fi
    checked_precondition check_ansible_ping
    checked_precondition check_supported_k8s_platforms
    checked_precondition check_k8s_firewall
    if [[ -n "${receipt_path}" ]]; then
      python3 "${SCRIPT_DIR}/core/operation_receipts.py" finish "${receipt_path}" || echo '確認試験用記録だけの保存に失敗しました。' >&2
    fi
    log "====== setup.sh precheck 完了。dry-run または本実行へ進めます ======"
    exit 0
  fi

  if [[ "${MODE}" == "all" || "${MODE}" == "control-plane" ]]; then
    check_argocd_key
    check_rook_env
  elif [[ "${MODE}" == "secrets" ]]; then
    check_argocd_key
    check_secrets_k8s_prerequisites
  fi

  confirm_execution
  check_collections
  run_ansible
  capture_runtime_images
  capture_build_evidence
  publish_greetmate_release

  log "====== setup.sh 完了 ======"
}

if [[ "${BASH_SOURCE[0]}" == "$0" ]]; then
  main "$@"
fi
