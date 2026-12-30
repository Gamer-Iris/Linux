######################################################################################################################################################
# ファイル   : test_release_order.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""A release must be published only when intended, and must never damage servers or past releases."""
import unittest

import yaml

from validate.crosscutting.test_shell_behavior import ROOT; from validate.crosscutting.test_shell_behavior import run

TOKEN = 'synthetic-token-value'


######################################################################################################################################################
# ReleaseOrderTestsクラス
# 構築と証跡が成功した場合だけReleaseを起動することを確認する。
######################################################################################################################################################
class ReleaseOrderTests(unittest.TestCase):
    ##################################################################################################################################################
    # executeメソッド
    # 構築・証跡・API状態を指定し、模擬コマンドの記録と終了結果を返す。
    ##################################################################################################################################################
    def execute(self, build_rc=0, evidence_rc=0, args='all --publish', auto='true', status=204, token=TOKEN, get_status=200):
        script = '''
export PATH=/usr/bin:/bin:$PATH
export LINUX_SETUP_ORCHESTRATED=1
source platforms/setup/setup.sh
LOG_DIR=$(mktemp -d)
LOG_FILE="${LOG_DIR}/setup.log"
trap 'rm -rf "${LOG_DIR}"' EXIT
log() { printf '%s\\n' "$*"; }
log_error() { printf '%s\\n' "$*" >&2; }
'''
        for name in (
            'check_prerequisites', 'check_not_root', 'check_settings',
            'check_git_checkout', 'check_roles', 'check_inventory',
            'check_ssh', 'check_appnotice', 'check_github_api_permissions',
            'check_argocd_key', 'check_rook_env', 'confirm_execution',
            'check_collections', 'capture_runtime_images'
        ):
            script += f'{name}() {{ :; }}\n'
        script += f'run_ansible() {{ echo BUILD; return {build_rc}; }}\n'
        script += f'capture_build_evidence() {{ echo EVIDENCE; return {evidence_rc}; }}\n'
        script += '''
yq() {
    case "$2" in
        *github.enabled*) echo true;;
        *github.owner*) echo synthetic-owner;;
        *github.repo*) echo synthetic-repo;;
        *github.token*) echo TOKEN_VALUE;;
        *github.build_release_workflow*) echo build-release.yml;;
        *github.build_release_ref*) echo main;;
        *github.dispatch_build_release*) echo AUTO_VALUE;;
        *) return 90;;
    esac
}
curl() {
    if [[ "$*" == *'/dispatches'* ]]; then
        echo "DISPATCH $*" >> "${LOG_DIR}/calls"
        printf STATUS_VALUE
    else
        printf GET_STATUS_VALUE
    fi
}
main ARGS_VALUE
cat "${LOG_DIR}/calls" 2>/dev/null || true
'''
        for name, value in (('TOKEN_VALUE', token), ('GET_STATUS_VALUE', str(get_status)), ('AUTO_VALUE', auto), ('STATUS_VALUE', str(status)), ('ARGS_VALUE', args)):
            script = script.replace(name, value)
        return run(script)

    ##################################################################################################################################################
    # test_success_dispatches_once_after_evidenceメソッド
    # 証跡採取の後に一度だけworkflowを起動することを確かめる。
    ##################################################################################################################################################
    def test_success_dispatches_once_after_evidence(self):
        result = self.execute(0, 0)
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertEqual(1, result.stdout.count('DISPATCH'))
        self.assertLess(result.stdout.index('EVIDENCE'), result.stdout.index('DISPATCH'))

    ##################################################################################################################################################
    # test_build_failure_never_dispatchesメソッド
    # 構築失敗時は証跡採取もRelease起動も行わないことを確かめる。
    ##################################################################################################################################################
    def test_build_failure_never_dispatches(self):
        result = self.execute(1, 0)
        self.assertNotEqual(0, result.returncode)
        self.assertNotIn('EVIDENCE', result.stdout)
        self.assertNotIn('workflow dispatch 完了', result.stdout)

    ##################################################################################################################################################
    # test_evidence_failure_never_dispatchesメソッド
    # 構築成功でも証跡検査が失敗すればReleaseを起動しない。
    ##################################################################################################################################################
    def test_evidence_failure_never_dispatches(self):
        result = self.execute(0, 1)
        self.assertNotEqual(0, result.returncode)
        self.assertIn('EVIDENCE', result.stdout)
        self.assertNotIn('workflow dispatch 完了', result.stdout)

    ##################################################################################################################################################
    # test_dry_run_opt_out_and_default_never_dispatchメソッド
    # 試行・明示無効・自動起動なしの既定値ではworkflowを起動しない。
    ##################################################################################################################################################
    def test_dry_run_opt_out_and_default_never_dispatch(self):
        for args, auto in (('all --dry-run', 'true'), ('all --no-publish', 'true'), ('all', 'false')):
            with self.subTest(args=args, auto=auto):
                result = self.execute(args=args, auto=auto)
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertNotIn('DISPATCH', result.stdout)

    ##################################################################################################################################################
    # test_missing_token_and_unreadable_workflow_stopメソッド
    # 認証不足とworkflow参照の拒否では、dispatchを開始しない。
    ##################################################################################################################################################
    def test_missing_token_and_unreadable_workflow_stop(self):
        for options in ({'token': ''}, {'get_status': 403}):
            result = self.execute(**options)
            self.assertNotEqual(0, result.returncode)
            self.assertNotIn('workflow dispatch 完了', result.stdout)
            self.assertNotIn(TOKEN, result.stdout + result.stderr)

    ##################################################################################################################################################
    # test_dispatch_never_deploys_and_never_prints_tokenメソッド
    # 起動成功・失敗のどちらもtokenを出さず、サーバー配備は無効にする。
    ##################################################################################################################################################
    def test_dispatch_never_deploys_and_never_prints_token(self):
        for status in (204, 403):
            with self.subTest(status=status):
                result = self.execute(status=status)
                self.assertEqual(status == 204, result.returncode == 0, result.stderr)
                self.assertNotIn(TOKEN, result.stdout + result.stderr)
                if status == 204:
                    self.assertIn('"deploy_to_servers":"false"', result.stdout)


######################################################################################################################################################
# ReleaseWorkflowTestsクラス
# 配備の排他と、既存Releaseを壊さない条件を確認する。
######################################################################################################################################################
class ReleaseWorkflowTests(unittest.TestCase):
    ##################################################################################################################################################
    # setUpメソッド
    # ReleaseとMinecraft保守のworkflowを読み込む。
    ##################################################################################################################################################
    def setUp(self):
        ##############################################################################################################################################
        # load 関数
        # 指定workflowをYAML値へ変換する。
        ##############################################################################################################################################
        def load(name):
            return yaml.safe_load((ROOT / '.github/workflows' / name).read_text(encoding='utf-8'))
        self.release = load('build-release.yml')

    ##################################################################################################################################################
    # test_release_does_not_deployメソッド
    # Release作成から実環境への別経路の配置と再読込を取り除いたことを確認する。
    ##################################################################################################################################################
    def test_release_does_not_deploy(self):
        # YAMLの「on」は真偽値として読み込まれる
        inputs = self.release[True]['workflow_dispatch']['inputs']
        self.assertEqual('false', inputs['deploy_to_servers']['default'])
        self.assertEqual(['false'], inputs['deploy_to_servers']['options'])
        self.assertNotIn('deploy-jar', self.release['jobs'])
        for job in self.release['jobs'].values():
            self.assertNotIn('self-hosted', str(job.get('runs-on', '')))
            for step in job.get('steps', []):
                script = step.get('run', '')
                self.assertNotIn('kubectl', script)
                self.assertNotIn('PlugMan', script)

    ##################################################################################################################################################
    # test_existing_release_is_never_replacedメソッド
    # 既存tag・Releaseを確認してから登録し、過去Releaseの削除を行わない。
    ##################################################################################################################################################
    def test_existing_release_is_never_replaced(self):
        steps = self.release['jobs']['build']['steps']
        scripts = [step.get('run', '') for step in steps]
        check = next(i for i, text in enumerate(scripts) if 'gh release view' in text and 'git ls-remote --tags' in text)
        publish = next(i for i, step in enumerate(steps) if 'action-gh-release' in step.get('uses', ''))
        self.assertLess(check, publish)
        for command in ('gh release delete', 'git push --delete', 'git tag -d'):
            self.assertNotIn(command, '\n'.join(scripts))


if __name__ == '__main__':
    unittest.main()
