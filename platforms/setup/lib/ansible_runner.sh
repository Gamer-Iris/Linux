#!/bin/bash

######################################################################################################################################################
# ファイル   : ansible_runner.sh
# 引数       : なし（setup.sh から source）
# 復帰値     : 0 （正常終了）
#            : 10（異常終了）
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

set -euo pipefail

# Ansible collections の準備と ansible-playbook 実行を担当する。
# run_ansibleは対象を変更し得るため、先にprecheckとconfirm_executionを通す。

######################################################################################################################################################
# check_collections 関数
# 同梱したAnsibleコレクションを照合して検索先を設定する。
# @param  なし
# @return なし
# @error  同梱collectionの不足または固定版との不一致で停止する。
######################################################################################################################################################
function check_collections() {
  ANSIBLE_COLLECTIONS_PATH=$(python3 "${SCRIPT_DIR}/bootstrap/verify_collections.py" --path)
  export ANSIBLE_COLLECTIONS_PATH
  export ANSIBLE_COLLECTIONS_SCAN_SYS_PATH=false
  log "同梱Ansible collectionsの固定版を確認しました"
}

######################################################################################################################################################
# build_ansible_args 関数
# プレイブックの実行引数を組み立てる。
# @param  なし
# @return なし
# @note   MODE による tag 補完は run_ansible 側で行う。
#         空白や日本語を含む task name を壊さないよう argv 配列で保持する。
######################################################################################################################################################
function build_ansible_args() {
  ANSIBLE_PLAYBOOK_ARGS=(-i "${INVENTORY_SCRIPT}")

  if [[ ${DRY_RUN} -eq 1 ]]; then
    ANSIBLE_PLAYBOOK_ARGS+=(--check)
  fi

  if [[ -n "${ANSIBLE_TAGS}" ]]; then
    ANSIBLE_PLAYBOOK_ARGS+=(--tags "${ANSIBLE_TAGS}")
  fi

  if [[ -n "${ANSIBLE_START_AT}" ]]; then
    ANSIBLE_PLAYBOOK_ARGS+=(--start-at-task "${ANSIBLE_START_AT}")
  fi

  if [[ -n "${ANSIBLE_LIMIT}" ]]; then
    ANSIBLE_PLAYBOOK_ARGS+=(--limit "${ANSIBLE_LIMIT}")
  fi
}

######################################################################################################################################################
# run_ansible 関数
# 実行モードに応じてタグを補い、プレイブックを実行する。
# @param  なし
# @return なし
# @error  ansible-playbook が失敗した場合は exit 10
# @note sudoの値は通常inventoryに載せない。
# @note 実行時だけLINUX_SETUP_EXPOSE_BECOME_PASSWORD=1で渡す。
######################################################################################################################################################
function run_ansible() {
  local ansible_ssh_args="-F /dev/null -C -o ControlMaster=no -o ControlPath=none -o ControlPersist=no -o StrictHostKeyChecking=yes -o UserKnownHostsFile=${HOME}/.ssh/known_hosts -o GlobalKnownHostsFile=/dev/null -o UpdateHostKeys=no -o IdentitiesOnly=yes -o PasswordAuthentication=no -o KbdInteractiveAuthentication=no"

  if [[ -z "${ANSIBLE_TAGS}" && "${MODE}" != "all" ]]; then
    ANSIBLE_TAGS="${MODE}"
  fi

  local extra_vars="settings_file=${SETTINGS_FILE}"

  if [[ -n "${MODE}" && "${MODE}" != "all" ]]; then
    extra_vars="${extra_vars} setup_mode=${MODE}"
  fi

  if [[ -f "${ROOK_ENV_FILE}" ]]; then
    extra_vars="${extra_vars} rook_env_file=${ROOK_ENV_FILE}"
  fi

  local -a ANSIBLE_PLAYBOOK_ARGS
  build_ansible_args

  local ansible_command
  printf -v ansible_command '%q ' ansible-playbook "${ANSIBLE_PLAYBOOK_ARGS[@]}" -e "${extra_vars}" "${SITE_YML}"

  log "Ansible 実行開始: ${ansible_command}"
  set +e
  ANSIBLE_SSH_ARGS="${ansible_ssh_args}" LINUX_SETUP_EXPOSE_BECOME_PASSWORD=1 ansible-playbook "${ANSIBLE_PLAYBOOK_ARGS[@]}" -e "${extra_vars}" "${SITE_YML}" 2>&1 | tee -a "${LOG_FILE}"
  local rc=${PIPESTATUS[0]}
  set -e

  if [[ ${rc} -ne 0 ]]; then
    log_error "Ansible 実行失敗 (rc=${rc})"
    exit 10
  fi

  log "Ansible 実行完了"
}
