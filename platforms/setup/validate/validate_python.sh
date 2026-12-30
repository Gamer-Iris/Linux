#!/bin/bash

######################################################################################################################################################
# ファイル   : validate_python.sh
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

# Python資材の構文を調べ、Git Bashのpython3 shim対策でpythonも代わりに使う。

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../../.." && pwd)"

echo "=== Python syntax check（Python 構文検証） ==="
PYTHON_BIN="${PYTHON_BIN:-}"

if [[ -z "${PYTHON_BIN}" ]]; then
  if command -v python3 >/dev/null 2>&1 && python3 -c 'import sys' >/dev/null 2>&1; then
    PYTHON_BIN="python3"
  elif command -v python >/dev/null 2>&1 && python -c 'import sys' >/dev/null 2>&1; then
    PYTHON_BIN="python"
  else
    echo "ERROR: python3 または python が見つからないか実行できません。" >&2
    exit 1
  fi
fi

"${PYTHON_BIN}" -m py_compile "${REPO_ROOT}/platforms/setup/inventory.py"
"${PYTHON_BIN}" -m py_compile "${REPO_ROOT}/platforms/setup/bootstrap/inventory_names.py"
"${PYTHON_BIN}" -m py_compile "${REPO_ROOT}/platforms/setup/bootstrap/render_environment.py"
"${PYTHON_BIN}" -m py_compile "${REPO_ROOT}/platforms/setup/validate/validate_k8s_policy.py"
"${PYTHON_BIN}" -m py_compile "${REPO_ROOT}/platforms/setup/validate/validate_readme_assets.py"
"${PYTHON_BIN}" -m py_compile "${REPO_ROOT}/platforms/setup/validate/validate_settings.py"
"${PYTHON_BIN}" -m py_compile "${REPO_ROOT}/platforms/setup/validate/crosscutting/test_validate_settings.py"
"${PYTHON_BIN}" -m py_compile "${REPO_ROOT}/platforms/setup/tools/sanitize_repository_remote.py"
"${PYTHON_BIN}" -m py_compile "${REPO_ROOT}/platforms/setup/validate/security/test_sanitize_repository_remote.py"
"${PYTHON_BIN}" -m py_compile "${REPO_ROOT}/platforms/appnotice/appNotice.py"
PYTHONPATH="${REPO_ROOT}/platforms/setup/validate${PYTHONPATH:+:${PYTHONPATH}}" \
  "${PYTHON_BIN}" "${SCRIPT_DIR}/required_runtime_tests.py" discover \
  -s "${REPO_ROOT}/platforms/setup/validate" -t "${REPO_ROOT}/platforms/setup" \
  -p 'test_*.py'
echo "PASSED: Python syntax check（Python 構文検証 OK）"
