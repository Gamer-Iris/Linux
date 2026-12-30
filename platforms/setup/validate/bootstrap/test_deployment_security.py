######################################################################################################################################################
# ファイル   : test_deployment_security.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""本番の保護、固定commit、アプリごとの配備先の制限を検査する。"""
import copy
from pathlib import Path
import re
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch
import yaml
sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from bootstrap import argocd_apply as deploy


######################################################################################################################################################
# DeploymentSecurityTestsクラス
# 参照や配備先の制限を外した変更を拒否する。
######################################################################################################################################################
class DeploymentSecurityTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_workflowsメソッド
    # 全Actionの完全SHAと本番jobのmain・先行確認・権限を検査する。
    ##################################################################################################################################################
    def test_workflows(self):
        for path in (deploy.ROOT / '.github/workflows').glob('*.yml'):
            doc = yaml.safe_load(path.read_text(encoding='utf-8'))
            self.assertEqual(doc['permissions'].get('contents'), 'read', path.name)
            for job in doc['jobs'].values():
                self.assertNotIn('self-hosted', job.get('runs-on', []))
                for step in job.get('steps', []):
                    action = step.get('uses', '')
                    if action and not action.startswith('./'):
                        self.assertRegex(action, r'^[\w.-]+/[\w./-]+@[0-9a-f]{40}$', path.name)

    ##################################################################################################################################################
    # test_projects_and_revisionsメソッド
    # Git参照とnamespaceを限定し、一般アプリへクラスタ権限を渡さない。
    ##################################################################################################################################################
    def test_projects_and_revisions(self):
        for path in (deploy.ROOT / 'platforms/kubernetes').glob('argo-cd-apps*.yml'):
            for source in yaml.safe_load_all(path.read_text(encoding='utf-8')):
                if not source:
                    continue
                project, app = deploy.prepare(source, 'a' * 40)
                self.assertNotEqual(app['spec']['project'], 'default')
                self.assertNotIn('*', str(project['spec']['destinations']))
                self.assertNotIn('argocd', [d['namespace'] for d in project['spec']['destinations']])
                for item in app['spec'].get('sources', [app['spec'].get('source')]):
                    if 'chart' not in item:
                        self.assertEqual(item['targetRevision'], 'a' * 40)
                if source['metadata']['name'] in ('homepage', 'minecraft', 'cloudflare', 'navidrome'):
                    self.assertEqual(project['spec']['clusterResourceWhitelist'], [])
                for field, bad in [('namespace', 'argocd'), ('server', 'https://other.invalid')]:
                    altered = copy.deepcopy(source)
                    altered['spec']['destination'][field] = bad
                    with self.assertRaises(deploy.SetupError):
                        deploy.prepare(altered, 'a' * 40)
                with self.assertRaises(deploy.SetupError):
                    deploy.prepare(source, 'main')

    ##################################################################################################################################################
    # test_worker_preflightメソッド
    # 配備前にtaintと優先度を確認し、欠落や読戻しの不一致で止める。
    ##################################################################################################################################################
    def test_worker_preflight(self):
        import json
        rules = deploy.placement
        nodes = [
            {'metadata': {'name': name, 'labels': {rules.HOST: name}}}
            for name in ('ubuntu-101', *rules.WORKERS)
        ]
        nodes[0]['metadata']['labels'][rules.CONTROL] = ''
        taint = {'key': rules.CONTROL, 'effect': 'NoSchedule'}
        current = {'metadata': {'name': rules.PRIORITY}, 'value': rules.VALUE, 'preemptionPolicy': 'PreemptLowerPriority'}
        for taints in ([], [dict(taint, effect='PreferNoSchedule')], [taint]):
            nodes[0]['spec'] = {'taints': taints}
            response = SimpleNamespace(stdout=json.dumps({'items': nodes}))
            with patch.object(deploy, 'command', return_value=response) as call, patch.object(deploy, 'approved_revision', return_value='a' * 40):
                if taints != [taint]:
                    with self.assertRaises(deploy.SetupError):
                        deploy.main(['3'])
                    self.assertEqual(1, call.call_count)
                    continue
                call.side_effect = [response, SimpleNamespace(stdout=''), None, SimpleNamespace(stdout=json.dumps(current)), None, None]
                deploy.main(['3'])
                self.assertEqual('create', call.call_args_list[2].args[0][1])
                self.assertEqual('get', call.call_args_list[3].args[0][1])
                self.assertEqual('apply', call.call_args_list[4].args[0][1])
                for bad in (dict(current, value=0), dict(current, globalDefault=True), dict(current, preemptionPolicy='Never')):
                    call.side_effect = [response, SimpleNamespace(stdout=json.dumps(bad))]
                    with self.assertRaises(deploy.SetupError):
                        deploy.prepare_workers()

    ##################################################################################################################################################
    # test_clean_main_gateメソッド
    # 別branch・未登録変更・異なる取得済みcommitなら適用しない。
    ##################################################################################################################################################
    def test_clean_main_gate(self):
        good = {'HEAD': 'a' * 40, '--show-current': 'main', 'origin/main': 'a' * 40, '--untracked-files=normal': ''}
        for override in ({}, {'--show-current': 'other'}, {'origin/main': 'b' * 40}, {'--untracked-files=normal': ' M file'}):
            answers = dict(good, **override)
            with patch.object(deploy, 'command', side_effect=lambda args, **kw: SimpleNamespace(stdout=answers[args[-1]].encode())):
                if override:
                    with self.assertRaises(deploy.SetupError):
                        deploy.approved_revision()
                else:
                    self.assertEqual(deploy.approved_revision(), 'a' * 40)


if __name__ == '__main__':
    unittest.main()
