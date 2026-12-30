#!/bin/bash

######################################################################################################################################################
# ファイル   : validate_readme.sh
# 引数       : [README path]（省略時: REPO_ROOT/README.md）
# 復帰値     : 0 （正常終了）
#            : 1 （異常終了）
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
REPO_ROOT="$(cd "${SCRIPT_DIR}/../../.." && pwd)"

README="${1:-${REPO_ROOT}/README.md}"
DOCS_DIR="${REPO_ROOT}/docs"
FAILED=0

if [[ ! -f "${README}" ]]; then
  echo "ERROR: README が見つかりません: ${README}" >&2
  exit 1
fi

# README.md を入口とし、詳細手順は docs/*.md へ分割する。
# 品質ゲートは入口・手順書と確認試験の補助説明を対象にする。
DOCS=("${README}" "${REPO_ROOT}/platforms/setup/tools/confirmation-test.md")
if [[ -d "${DOCS_DIR}" ]]; then
  while IFS= read -r -d '' doc; do
    DOCS+=("${doc}")
  done < <(find "${DOCS_DIR}" -maxdepth 1 -type f -iname "*.md" -print0 | sort -z)
fi

DOC_CORPUS="$(mktemp)"
trap 'rm -f "${DOC_CORPUS}"' EXIT
for doc in "${DOCS[@]}"; do
  cat "${doc}" >> "${DOC_CORPUS}"
  printf '\n' >> "${DOC_CORPUS}"
done

echo "=== README quality gate（README 品質検証）: ${DOCS[*]} ==="

######################################################################################################################################################
# check_absent 関数
# 廃止した記述が手順書に残っていないかを調べる。
######################################################################################################################################################
check_absent() {
  local pattern="$1"
  local message="$2"
  if grep -nE "${pattern}" "${DOC_CORPUS}"; then
    echo "ERROR: ${message}" >&2
    FAILED=1
  fi
}

# 「手順5」はスペースなし表記で禁止。「手順 5「...」」はスペースあり表記で許可。
check_absent '手順([0-9]|０|１|２|３|４|５|６|７|８|９)+' \
  "固定手順番号参照が残っています。章名で参照してください。"
# 「details 5」は Markdown 実装寄り表記で禁止。利用者向けには「手順 5」を使う。
check_absent 'details[[:space:]]+[0-9]' \
  "detailsの番号ではなく、参照先の見出しを示してください。"
if grep -nF -e '★⑪' -e '★⑫' "${DOC_CORPUS}"; then
  echo "ERROR: 古い星印プレースホルダー参照が残っています。意味のある名前へ置換してください。" >&2
  FAILED=1
fi
check_absent 'inventory\.py' \
  "実行入口はinventory.shです。"
check_absent '【操作方法】' \
  "旧見出し【操作方法】が残っています。【運用手順】等へ分離してください。"
check_absent 'ssh-keygen -t ed25519 -f \./argo' \
  "古い Argo CD Deploy Key 作成例が残っています。~/.ssh/argo を使用してください。"
check_absent 'platforms/scripts/(validate_readme|validate_shell_safety|validate_python|validate_k8s_policy|check_secrets)\.(sh|py)' \
  "品質検証スクリプトの旧パスが残っています。platforms/setup/validate/ に統一してください。"
check_absent 'platforms/scripts/(minecraft_start|minecraft_stop|minecraft_backup_server|minecraft_restore_server|kubernetes_cron)\.sh' \
  "運用にはplatforms/setup/setup.shの該当する入口を使ってください。"

######################################################################################################################################################
# check_required_text 関数
# 構築手順に必要な記述と実資材を照合する。
######################################################################################################################################################
check_required_text() {
  local text="$1"
  local message="$2"
  if ! grep -Fq -- "${text}" "${DOC_CORPUS}"; then
    echo "ERROR: ${message}: ${text}" >&2
    FAILED=1
  fi
}

for required_path in \
  "platforms/setup/setup.sh" \
  "platforms/setup/bootstrap/bootstrap.sh" \
  "platforms/setup/site.yml" \
  "platforms/setup/requirements.yml" \
  "platforms/setup/validate/validate_all.sh" \
  "platforms/setup/tools/capture-build-evidence.sh" \
  "platforms/settings/settings_secret_template.yml" \
  "platforms/kubernetes/argo-cd-apps-deployment1.yml" \
  "platforms/kubernetes/argo-cd-apps-deployment2.yml" \
  "platforms/kubernetes/argo-cd-apps-deployment3.yml"; do
  if [[ ! -f "${REPO_ROOT}/${required_path}" ]]; then
    echo "ERROR: README 構築手順に必要な資材が見つかりません: ${required_path}" >&2
    FAILED=1
  fi
done

for mode in all common update control-plane secrets workers node-config; do
  if ! grep -Eq "^[[:space:]]{2}${mode}[[:space:]]" "${REPO_ROOT}/platforms/setup/setup.sh"; then
    echo "ERROR: README が案内する setup.sh MODE が実装されていません: ${mode}" >&2
    FAILED=1
  fi
done

for option in --dry-run --precheck --yes --no-publish --publish --skip-manual --tags --start-at --limit; do
  if ! grep -Fq -- "${option}" "${REPO_ROOT}/platforms/setup/setup.sh"; then
    echo "ERROR: README が案内する setup.sh option が実装されていません: ${option}" >&2
    FAILED=1
  fi
done

check_required_text "Deploy Key" "Linux専用のDeploy Keyの説明がありません"
# shellcheck disable=SC2016
check_absent '`settings_secret.yml` が各対象サーバーに存在することが' \
  "settings_secret.yml の正本は setup.sh実行ホストです。全対象サーバー必須という古い説明を削除してください。"

# 自動処理の動作テストはvalidate_python.shで実行する。
check_required_text 'DEFAULT_FORWARD_POLICY="ACCEPT"' "Kubernetes VM の UFW forwarding 設定が README にありません"
check_required_text "k8s node" "対象のk8s nodeが手順書にありません"
check_required_text "architecture" "OSとarchitectureの確認がありません"
if ! grep -Fq 'check_supported_k8s_platforms' "${REPO_ROOT}/platforms/setup/setup.sh"; then
  echo "ERROR: setup.sh --precheck がk8s nodeのOS・architecture検証を呼び出していません。" >&2
  FAILED=1
fi
check_required_text "versions.lock.json" "採用版lockの説明がREADMEにありません"
check_required_text "runtime-images-" "導入済みimage digestの記録手順が README にありません"
check_required_text "build-evidence-" "構築完了時のnode / Pod / Argo CD証跡が README にありません"
check_required_text "./validate_all.sh" "一括品質ゲートの実行手順が README にありません"
if ! grep -Fq -- 'capture_build_evidence' "${REPO_ROOT}/platforms/setup/setup.sh"; then
  echo "ERROR: setup.sh が構築完了証跡を採取していません。" >&2
  FAILED=1
fi
check_required_text 'Git remote' '記録する取得元の注意がありません'
if [[ ! -f "${REPO_ROOT}/platforms/setup/tools/sanitize_repository_remote.py" ]] || \
  ! grep -Fq -- 'sanitize_repository_remote.py' "${REPO_ROOT}/platforms/setup/tools/capture-build-evidence.sh"; then
  echo "ERROR: 構築証跡に保存するGit remoteのサニタイズ処理がありません。" >&2
  FAILED=1
fi
if ! grep -Fq -- 'if [[ ${DRY_RUN} -eq 1 || "${MODE}" != "all" ]]; then' "${REPO_ROOT}/platforms/setup/setup.sh"; then
  echo "ERROR: 全clusterの構築完了証跡は setup.sh all の本実行だけに限定してください。" >&2
  FAILED=1
fi
check_required_text "versions_rollback.yml" "最新版導入前の rollback 情報が README にありません"
check_required_text 'versions.git_revision' 'Argo CDの参照先設定がありません'
check_required_text 'upstream' '追跡先の確認がありません'
if ! grep -Fq -- 'platforms/settings/versions_rollback.yml)' "${REPO_ROOT}/platforms/setup/lib/validation.sh"; then
  echo "ERROR: precheckの未反映差分検査にversions_rollback.ymlが含まれていません。" >&2
  FAILED=1
fi
# shellcheck disable=SC2016
if ! grep -Fq -- 'expected=origin/${target_branch}' "${REPO_ROOT}/platforms/setup/lib/validation.sh"; then
  echo "ERROR: precheckにArgo CD参照branchの一致検査がありません。" >&2
  FAILED=1
fi
check_required_text 'registry-1.docker.io' "Docker Hub registryのoutbound要件がREADMEにありません"
if ! grep -Fq 'check_build_dependency_connectivity' "${REPO_ROOT}/platforms/setup/setup.sh"; then
  echo "ERROR: setup.sh --precheck が構築依存endpointの到達性検証を呼び出していません。" >&2
  FAILED=1
fi
check_required_text '9台' '設定の配布台数がありません'
if ! grep -Fq -- 'validate_settings.py" --allow-unreviewed' "${REPO_ROOT}/platforms/setup/bootstrap/bootstrap.sh"; then
  echo "ERROR: bootstrap.sh が互換性レビュー前のmanifest生成を許可していません。" >&2
  FAILED=1
fi
check_required_text "appnotice.enabled=false" "appNoticeを無効化する手順がREADMEにありません"
check_required_text 'setup.sh operations' '定期運用を有効にする入口が手順書にありません'
check_required_text 'pve-04・pve-05' '再起動の確認が必要な対象が手順書にありません'
check_required_text '7946/tcp,udp' \
  "MetalLB memberlist の役割別通信要件が README にありません"

# 入口・手順書4件と確認試験の補助説明以外のMarkdown作成を禁止する。
extra_markdown=$(find "${REPO_ROOT}" -type f -iname "*.md" \
  ! -path "${REPO_ROOT}/README.md" \
  ! -path "${DOCS_DIR}/setup.md" \
  ! -path "${DOCS_DIR}/operations.md" \
  ! -path "${DOCS_DIR}/minecraft.md" \
  ! -path "${REPO_ROOT}/platforms/setup/tools/confirmation-test.md" \
  -print)
if [[ -n "${extra_markdown}" ]]; then
  echo "${extra_markdown}"
  echo "ERROR: 入口・手順書4件と確認試験の補助説明以外のMarkdownがあります。既存の該当文書へ統合してください。" >&2
  FAILED=1
fi

# 自動実行の順序とRook資材はvalidate_python.shの動作テストで検査する。

######################################################################################################################################################
# Markdown 構造チェック（改行崩れ・可読性劣化の再発防止。各手順書ファイルごとに検証する）
######################################################################################################################################################
for doc in "${DOCS[@]}"; do
  doc_label="${doc#"${REPO_ROOT}/"}"

  fence_count=$(grep -c '^```' "${doc}" || true)
  if (( fence_count % 2 != 0 )); then
    echo "ERROR: ${doc_label} の fenced code block 数が奇数です（${fence_count} 個）。閉じ忘れがあります。" >&2
    FAILED=1
  fi

  if grep -nE '^#{1,6} .*(\*\*|```|\|---\|)' "${doc}"; then
    echo "ERROR: ${doc_label} の見出し行に本文・表・コードブロックが連結されています。改行が崩れています。" >&2
    FAILED=1
  fi

  if grep -nPzo '\n\n\n\n' "${doc}" >/dev/null 2>&1; then
    echo "ERROR: ${doc_label} に3行以上の連続空行があります。" >&2
    FAILED=1
  fi
done

table_sep_count=$(grep -c '|---|' "${DOC_CORPUS}" || true)
if [[ "${table_sep_count}" -eq 0 ]]; then
  echo "ERROR: 手順書一式に表区切り（|---|）が見つかりません。表が崩れている可能性があります。" >&2
  FAILED=1
fi

h2_count=$(grep -c '^## ' "${DOC_CORPUS}" || true)
if [[ "${h2_count}" -eq 0 ]]; then
  echo "ERROR: 手順書一式に ## 見出しが見つかりません。" >&2
  FAILED=1
fi

if [[ ${FAILED} -eq 0 ]]; then
  echo "PASSED: README quality gate（README 品質検証 OK）"
else
  echo "FAILED: README quality gate（README 品質検証 NG）" >&2
fi

exit "${FAILED}"
