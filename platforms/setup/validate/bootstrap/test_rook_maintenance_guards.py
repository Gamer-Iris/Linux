######################################################################################################################################################
# ファイル   : test_rook_maintenance_guards.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Reject unreviewed Rook code and unsafe maintenance settings before execution."""
import hashlib
import pathlib
import tempfile
import unittest

import jinja2
import yaml

from validate.crosscutting.test_shell_behavior import ROOT; from validate.crosscutting.test_shell_behavior import run


######################################################################################################################################################
# RookMaintenanceGuardTestsクラス
# Rookの未確認配布物と安全でない保守実行を拒否することを確認する。
######################################################################################################################################################
class RookMaintenanceGuardTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_rook_version_change_requires_new_reviewメソッド
    # Argo CDのRook版と設定の版が一致しなければ止まることを確かめる。
    ##################################################################################################################################################
    def test_rook_version_change_requires_new_review(self):
        tasks = yaml.safe_load((ROOT / 'platforms/setup/roles/control_plane/tasks/rook.yml').read_text(encoding='utf-8'))
        gate = next(t for t in tasks if t.get('ansible.builtin.assert', {}).get('fail_msg', '').startswith('Rook版'))
        check = jinja2.Environment(autoescape=jinja2.select_autoescape(default_for_string=False), undefined=jinja2.StrictUndefined).compile_expression(gate['ansible.builtin.assert']['that'][0])
        self.assertTrue(check(_rook_target_revision={'stdout': '1.2.3\n'}, versions={'rook_chart': '1.2.3'}))
        self.assertFalse(check(_rook_target_revision={'stdout': '1.2.4'}, versions={'rook_chart': '1.2.3'}))

    ##################################################################################################################################################
    # test_rook_import_requires_matching_review_digestメソッド
    # 実行前に承認済みdigestと照合し、改変・照合ファイル欠落を拒否することを確かめる。
    ##################################################################################################################################################
    def test_rook_import_requires_matching_review_digest(self):
        tasks = yaml.safe_load((ROOT / 'platforms/setup/roles/control_plane/tasks/rook.yml').read_text(encoding='utf-8'))
        gate = next(t for t in tasks if t.get('ansible.builtin.assert', {}).get('fail_msg', '').startswith('レビュー済み'))
        execution = next(t for t in tasks if t.get('register') == '_import_result')
        self.assertLess(tasks.index(gate), tasks.index(execution))
        with tempfile.TemporaryDirectory() as temp:
            folder = pathlib.Path(temp) / 'rook-reviewed/1.2.3'
            folder.mkdir(parents=True)
            digest_file = folder / 'import-external-cluster.sha256'
            reviewed = b'echo reviewed\n'
            digest_file.write_text(hashlib.sha256(reviewed).hexdigest() + '\n', encoding='ascii')
            env = jinja2.Environment(autoescape=jinja2.select_autoescape(default_for_string=False), undefined=jinja2.StrictUndefined)
            env.globals['lookup'] = lambda plugin, path: pathlib.Path(path).read_text(encoding='ascii')
            check = env.compile_expression(gate['ansible.builtin.assert']['that'][0])
            for contents, accepted in ((reviewed, True), (b'echo modified\n', False)):
                result = check(
                    playbook_dir=temp, versions={'rook_chart': '1.2.3'},
                    _reviewed_rook_import={'stat': {'checksum': hashlib.sha256(contents).hexdigest()}}
                )
                self.assertEqual(accepted, result)
            digest_file.unlink()
            with self.assertRaises(FileNotFoundError):
                check(
                    playbook_dir=temp, versions={'rook_chart': '1.2.3'},
                    _reviewed_rook_import={'stat': {'checksum': hashlib.sha256(reviewed).hexdigest()}}
                )

    ##################################################################################################################################################
    # test_maintenance_settings_gate_rejects_missing_or_unsafe_fileメソッド
    # 緊急復元で設定の欠落・広い権限・所有者違いを拒否し、通常の再読込と区別する。
    ##################################################################################################################################################
    def test_maintenance_settings_gate_rejects_missing_or_unsafe_file(self):
        source = (ROOT / 'platforms/setup/tools/minecraft-maintenance.sh').read_text(encoding='utf-8')
        preflight = 'case ' + source.split('case ', 1)[1].split('DISABLED_TASK_MESSAGE=', 1)[0]
        with tempfile.TemporaryDirectory(prefix='.maintenance-test-', dir=ROOT) as temp:
            folder = pathlib.Path(temp)
            settings = folder / 'settings.yml'
            settings.write_text('synthetic: true\n', encoding='ascii')
            for exists, mode, owner, accepted in (
                (True, '600', '42', True),
                (False, '600', '42', False),
                (True, '644', '42', False),
                (True, '600', '43', False)
            ):
                path = settings if exists else folder / 'missing.yml'
                script = f'''export PATH=/usr/bin:/bin:$PATH
INPUT_TASK=pvc-emergency-start
SETTINGS_FILE="$PWD/{path.relative_to(ROOT).as_posix()}"
stat() {{ case "$2" in %a) echo {mode};; %u) echo {owner};; esac; }}
id() {{ echo 42; }}
''' + preflight + '\necho EXECUTION_ALLOWED\n'
                result = run(script)
                self.assertEqual(accepted, result.returncode == 0, result.stderr)
                self.assertEqual(accepted, 'EXECUTION_ALLOWED' in result.stdout)
        result = run(
            'export PATH=/usr/bin:/bin:$PATH\nINPUT_TASK=bluemap-reload\nSETTINGS_FILE=/missing\n'
            + preflight + '\necho EXECUTION_ALLOWED\n'
        )
        self.assertEqual(0, result.returncode, result.stderr)
        self.assertIn('EXECUTION_ALLOWED', result.stdout)

    ##################################################################################################################################################
    # test_initial_setup_lock_blocks_maintenance_on_present_or_api_failureメソッド
    # 初期設定ロックがある場合もAPI失敗の場合も保守操作を止めることを確かめる。
    ##################################################################################################################################################
    def test_initial_setup_lock_blocks_maintenance_on_present_or_api_failure(self):
        guard = (ROOT / 'platforms/setup/tools/minecraft-initial-guard.sh').read_text(encoding='utf-8')
        for output, status, expected in (('', 0, 0), ('configmap/linux-initial-setup-lock', 0, 10), ('', 1, 10)):
            script = f"kubectl() {{ printf '%s' '{output}'; return {status}; }}\n" + guard
            result = run(script)
            self.assertEqual(expected, result.returncode, result.stderr)


if __name__ == '__main__':
    unittest.main()
