######################################################################################################################################################
# ファイル   : test_automation_gate.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""初期見送り、運用開始、期限切れを模擬する。"""
import json
from pathlib import Path
import tempfile
import unittest
import urllib.error
from unittest.mock import Mock, patch

from bootstrap import automation_gate as gate
from confirmation.configuration import confirmation_proposals as proposals
from versions import version_health


######################################################################################################################################################
# AutomationGateTestsクラス
# 未準備を成功証拠へ変えず、開始後の失敗を残す。
######################################################################################################################################################
class AutomationGateTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_initial_ready_maintenance_and_expiryメソッド
    # 空欄だけを初期状態とし、期限・型の異常は拒否する。
    ##################################################################################################################################################
    def test_initial_ready_maintenance_and_expiry(self):
        self.assertFalse(gate.decision('', 100))
        self.assertTrue(gate.decision('{"production":true}', 100))
        self.assertFalse(gate.decision('{"production":true,"maintenance_until":200}', 100))
        for raw in ('invalid', '[]', '{"production":false}', '{"production":"true"}', '{"maintenance_until":99}', '{"maintenance_until":1000000}'):
            with self.subTest(raw=raw), self.assertRaises(ValueError):
                gate.decision(raw, 100)

    ##################################################################################################################################################
    # test_update_preserves_flags_and_does_not_extend_maintenanceメソッド
    # 作成・再実行・再構築後の開始を実際のAPI要求へ照合する。
    ##################################################################################################################################################
    def test_update_preserves_flags_and_does_not_extend_maintenance(self):
        saved = {}

        ##############################################################################################################################################
        # api 関数
        # 秘密を保存せず、変数だけを模擬する。
        ##############################################################################################################################################
        def api(path, token, method='GET', data=None):
            if method != 'GET':
                saved.update(data)
                return None
            if not saved:
                raise urllib.error.HTTPError('https://example.invalid', 404, '', {}, None)
            return saved
        settings = {'github': {'owner': 'fixture', 'repo': 'Linux', 'token': 'synthetic'}}
        gate.update(settings, 'updates', api=api)
        gate.update(settings, 'production', api=api)
        gate.update(settings, 'maintenance', api=api, now=100)
        gate.update(settings, 'maintenance', api=api, now=200)
        self.assertEqual({'updates': True, 'production': True, 'maintenance_until': 86500}, json.loads(saved['value']))
        gate.update(settings, 'production', api=api)
        self.assertEqual({'updates': True, 'production': True}, json.loads(saved['value']))
        with self.assertRaises(OSError):
            gate.update(settings, 'production', api=Mock(side_effect=OSError('unavailable')))

    ##################################################################################################################################################
    # test_deferred_success_is_not_proposal_evidence_or_health_successメソッド
    # job見送り後のsuccessも、提案と版監視の両入口で拒否する。
    ##################################################################################################################################################
    def test_deferred_success_is_not_proposal_evidence_or_health_success(self):
        for conclusion in ('success', 'skipped'):
            run = {'id': 1, 'conclusion': conclusion, 'display_title': gate.DEFERRED, 'head_branch': 'main'}
            self.assertTrue(gate.deferred(run))
            with patch.object(proposals, 'github', side_effect=[{'workflow_runs': [run]}, []]), self.assertRaises(Exception):
                proposals.latest({'github': {'owner': 'fixture'}}, allow_empty=True)
            with tempfile.TemporaryDirectory() as folder, patch.object(version_health, 'github', side_effect=[{'sha': 'a' * 40}, {'workflow_runs': [run]}, []]), patch.object(version_health, 'remote_lock', return_value={}), patch.object(version_health, 'actual', return_value=[]), patch('maintenance.health_operations.security_notify'):
                version_health.check({'github': {'owner': 'fixture'}}, Path(folder))
                result = json.loads((Path(folder) / 'version-health.json').read_text())
                self.assertEqual('skipped', result['conclusion'])

    ##################################################################################################################################################
    # test_workflow_first_push_only_and_release_guard_dependencyメソッド
    # 初回pushだけの条件と、guard成功への依存を資材で確かめる。
    ##################################################################################################################################################
    def test_workflow_first_push_only_and_release_guard_dependency(self):
        import yaml
        root = Path(__file__).resolve().parents[4]
        for name, job in [('build-release', 'production-guard'), ('version-proposal', 'propose')]:
            workflow = yaml.safe_load((root / '.github/workflows' / (name + '.yml')).read_text(encoding='utf-8'))
            condition = workflow['jobs'][job]['if']
            self.assertIn("github.event_name == 'push' && github.event.before == '" + '0' * 40 + "'", condition)
            self.assertIn(gate.DEFERRED, workflow['run-name'])
            for event in ('push', 'workflow_dispatch', 'schedule'):
                for initial in (True, False):
                    for ready in (True, False):
                        expression = condition.removeprefix('${{ ').removesuffix(' }}')
                        expression = expression.replace("github.ref", repr("refs/heads/main"))
                        expression = expression.replace("github.event_name", repr(event)).replace('github.event.before', repr(('0' if initial else 'a') * 40))
                        expression = expression.replace("fromJSON(vars.LINUX_AUTOMATION || '{}').updates", str(ready))
                        expression = expression.replace('&&', ' and ').replace('||', ' or ').replace('!', ' not ').strip()
                        expected = not (event == 'push' and initial) and not (name == 'version-proposal' and event == 'schedule' and not ready)
                        self.assertEqual(expected, eval(expression, {'__builtins__': {}}, {}))
        build = yaml.safe_load((root / '.github/workflows/build-release.yml').read_text(encoding='utf-8'))
        self.assertEqual('production-guard', build['jobs']['build']['needs'])
        setup = root / 'platforms/setup'
        tasks = yaml.safe_load((setup / 'roles/control_plane/tasks/github_integration.yml').read_text(encoding='utf-8'))
        task = next(row for row in tasks if row['name'] == 'productionをmainだけに制限して確認')
        entry = task['ansible.builtin.command']['argv'][1].replace('{{ playbook_dir }}', str(setup))
        self.assertTrue(Path(entry).is_file())
