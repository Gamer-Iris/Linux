#!/bin/bash

######################################################################################################################################################
# ファイル   : validate_all.sh
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
# リポジトリの検査を順番に実行し、失敗時は停止する。

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../../.." && pwd)"

required_commands=(python3)
for command_name in "${required_commands[@]}"; do
  if ! command -v "${command_name}" >/dev/null 2>&1; then
    echo "ERROR: 必須検証コマンドが見つかりません: ${command_name}" >&2
    echo "docs/operations.md 手順10「検証・品質ゲート」の導入手順を実行してください。" >&2
    exit 1
  fi
done

ACTIONLINT_BIN="${ACTIONLINT_BIN:-actionlint}"
if [[ "${ACTIONLINT_BIN}" == */* ]]; then
  if [[ ! -x "${ACTIONLINT_BIN}" ]]; then
    echo "ERROR: ACTIONLINT_BIN が実行できません: ${ACTIONLINT_BIN}" >&2
    exit 1
  fi
elif ! command -v "${ACTIONLINT_BIN}" >/dev/null 2>&1; then
  echo "ERROR: 必須検証コマンドが見つかりません: ${ACTIONLINT_BIN}" >&2
  echo "docs/operations.md 手順10「検証・品質ゲート」の導入手順を実行してください。" >&2
  exit 1
fi

bash "${SCRIPT_DIR}/check_secrets.sh"
bash "${SCRIPT_DIR}/validate_readme.sh"
bash "${SCRIPT_DIR}/validate_shell_safety.sh"
bash "${SCRIPT_DIR}/validate_workflow_structure.sh"
bash "${SCRIPT_DIR}/validate_python.sh"
python3 "${SCRIPT_DIR}/validate_readme_assets.py"
python3 "${SCRIPT_DIR}/validate_k8s_policy.py"
python3 "${SCRIPT_DIR}/validate_capacity.py"
python3 "${SCRIPT_DIR}/validate_comments.py"
python3 "${SCRIPT_DIR}/validate_layout.py"
python3 "${SCRIPT_DIR}/validate_workflow_shell.py"
"${ACTIONLINT_BIN}" -shellcheck= "${REPO_ROOT}"/.github/workflows/*.yml

echo "PASSED: repository validation suite"
