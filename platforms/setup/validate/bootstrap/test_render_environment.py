######################################################################################################################################################
# ファイル   : test_render_environment.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Regression checks for environment rendering and deployment prerequisites."""
import importlib.util
import pathlib
import unittest

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[4]
spec = importlib.util.spec_from_file_location('renderer', ROOT / 'platforms/setup/bootstrap/render_environment.py')
renderer = importlib.util.module_from_spec(spec)
spec.loader.exec_module(renderer)


######################################################################################################################################################
# RenderingTestsクラス
# 環境固有値を安全に置換し、何度生成しても結果が安定することを確認する。
######################################################################################################################################################
class RenderingTests(unittest.TestCase):
    ##################################################################################################################################################
    # setUpメソッド
    # 雛形から試験設定を読み、GitHubの識別子を試験値にする。
    ##################################################################################################################################################
    def setUp(self):
        self.settings = yaml.safe_load((ROOT / 'platforms/settings/settings_secret_template.yml').read_text(encoding='utf-8'))
        self.settings['github'].update(owner='test-owner', repo='test-repo')

    ##################################################################################################################################################
    # outputsメソッド
    # 全対象ファイルを希望値で生成し、再生成用の入力も受け取る。
    ##################################################################################################################################################
    def outputs(self, target, sources=None):
        return {
            f: renderer.render((sources or {}).get(f, (ROOT / f).read_text(encoding='utf-8')), f, target)
            for f in renderer.FILES
        }

    ##################################################################################################################################################
    # test_ip_swap_and_repeated_render_without_stateメソッド
    # IPの入替えと後の設定変更を、古い置換状態に依存せず正しく生成する。
    ##################################################################################################################################################
    def test_ip_swap_and_repeated_render_without_state(self):
        ips = self.settings['network']['service_ips']
        ips['argocd'], ips['grafana'] = ips['grafana'], ips['argocd']
        target = renderer.desired(self.settings)
        outputs = self.outputs(target)
        argocd = yaml.safe_load(outputs['platforms/kubernetes/apps/argo-cd/argo-cd-custom.yml'])
        monitoring = yaml.safe_load(outputs['platforms/kubernetes/apps/monitoring/values.yml'])
        self.assertEqual(ips['argocd'], argocd['server']['service']['loadBalancerIP'])
        self.assertEqual(ips['grafana'], monitoring['grafana']['service']['loadBalancerIP'])
        self.assertEqual(outputs, self.outputs(target, outputs))
        self.settings['github'].update(owner='new-owner', repo='new-repo')
        self.settings['network']['service_ips']['argocd'] = '192.168.11.90'
        fresh = self.outputs(renderer.desired(self.settings), outputs)
        self.assertEqual('192.168.11.90', yaml.safe_load(fresh['platforms/kubernetes/apps/argo-cd/argo-cd-custom.yml'])['server']['service']['loadBalancerIP'])
        for f, text in fresh.items():
            if 'argo-cd-apps-deployment' in f:
                for doc in yaml.safe_load_all(text):
                    sources = doc['spec'].get('sources', [doc['spec'].get('source')])
                    for source in sources:
                        if 'path' in source or 'ref' in source:
                            self.assertEqual('https://github.com/new-owner/new-repo.git', source['repoURL'])

    ##################################################################################################################################################
    # test_versions_and_unrelated_content_preservedメソッド
    # 環境値の生成でimage・Paper版・既存コメントを変えないことを確かめる。
    ##################################################################################################################################################
    def test_versions_and_unrelated_content_preserved(self):
        target = renderer.desired(self.settings)
        for f, output in self.outputs(target).items():
            before = (ROOT / f).read_text(encoding='utf-8')
            # イメージとPaperのVERSION指定をバイト単位で保つ。
            selected = lambda s: [line for line in s.splitlines() if 'image:' in line or 'VERSION' in line]
            self.assertEqual(selected(before), selected(output), f)
            self.assertEqual(
                [l for l in before.splitlines() if l.startswith('#')],
                [l for l in output.splitlines() if l.startswith('#')], f
            )

    ##################################################################################################################################################
    # test_network_storage_and_chart_fieldsメソッド
    # Service IP・MetalLB範囲・CephFS名とpoolを指定した値へ生成する。
    ##################################################################################################################################################
    def test_network_storage_and_chart_fields(self):
        target = renderer.desired(self.settings)
        target.update(
            mariadb_cluster_ip='10.96.0.25', metallb_pool='192.168.11.81-192.168.11.99',
            cephfs_name='other-fs', cephfs_data_pool='other-pool', git_revision='main'
        )
        outputs = self.outputs(target)
        db = list(yaml.safe_load_all(outputs['platforms/kubernetes/apps/mariadb-phpmyadmin/mariadb-phpmyadmin-mariadb-deployment.yml']))
        self.assertEqual('10.96.0.25', next(d for d in db if d['kind'] == 'Service')['spec']['clusterIP'])
        pools = list(yaml.safe_load_all(outputs['platforms/kubernetes/apps/metallb/metallb-config.yml']))
        self.assertEqual([target['metallb_pool']], pools[0]['spec']['addresses'])
        for doc in yaml.safe_load_all(outputs['platforms/kubernetes/apps/storages/cephfs-sc.yml']):
            self.assertEqual('other-fs', doc['parameters']['fsName'])
            self.assertEqual('other-pool', doc['parameters']['pool'])


######################################################################################################################################################
# tasks 関数
# block・rescue・alwaysを含む入れ子のAnsibleタスクを列挙する。
######################################################################################################################################################
def tasks(items):
    if isinstance(items, list):
        for task in items:
            if isinstance(task, dict):
                yield task
                for key in ('block', 'rescue', 'always'):
                    yield from tasks(task.get(key))


######################################################################################################################################################
# DeploymentPolicyTestsクラス
# shellの実行系とユーザーホーム参照が配備条件に合うことを確認する。
######################################################################################################################################################
class DeploymentPolicyTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_bash_tasks_have_explicit_interpreterメソッド
    # Bash固有構文を使うタスクに/bin/bashが明示されていることを確かめる。
    ##################################################################################################################################################
    def test_bash_tasks_have_explicit_interpreter(self):
        for path in (ROOT / 'platforms/setup/roles').rglob('*.yml'):
            for task in tasks(yaml.safe_load(path.read_text(encoding='utf-8'))):
                shell = task.get('ansible.builtin.shell', '')
                if 'pipefail' in shell or '[[' in shell:
                    self.assertEqual('/bin/bash', task.get('args', {}).get('executable'), (str(path), task['name']))


if __name__ == '__main__':
    unittest.main()
