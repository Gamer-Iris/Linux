######################################################################################################################################################
# ファイル   : test_confirmation_homepage_isolated.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""隔離資源と本番の境界、失敗時の回収、今回の実行との一致を確認する。"""
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import yaml
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from confirmation.configuration import confirmation_homepage_isolated as subject


######################################################################################################################################################
# IsolatedHomepageTestsクラス
# 登録資材を読んだ検査器を、実接続なしで動かす。
######################################################################################################################################################
class IsolatedHomepageTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_resources_match_productionメソッド
    # 同じ版・部品・保護設定で、秘密や本番PVCを参照しない。
    ##################################################################################################################################################
    def test_resources_match_production(self):
        resources, pod = subject.objects('test-confirmation-' + 'a'*16, 'a'*32)
        root = Path(__file__).resolve().parents[5]
        rows = list(yaml.safe_load_all(((Path(__file__).resolve().parents[5] / 'platforms/kubernetes/apps/homepage/homepage-deployment.yml')).read_text(encoding='utf8')))
        original = next(row for row in rows if row['kind'] == 'Deployment' and row['metadata']['name'] == 'homepage-information')['spec']['template']['spec']
        self.assertEqual(original['securityContext'], pod['spec']['securityContext'])
        for key in ('image', 'securityContext', 'resources'):
            self.assertEqual(original['containers'][0][key], pod['spec']['containers'][0][key])
        self.assertFalse(pod['spec']['automountServiceAccountToken'])
        self.assertFalse(any('secret' in volume for volume in pod['spec']['volumes']))
        self.assertEqual(['data'], [volume['persistentVolumeClaim']['claimName'] for volume in pod['spec']['volumes'] if 'persistentVolumeClaim' in volume])
        policy = next(row for row in resources if row['kind'] == 'NetworkPolicy')
        self.assertEqual([], policy['spec']['egress'])
        self.assertEqual([], policy['spec']['ingress'])
        for row in resources:
            self.assertEqual('a'*32, row['metadata']['annotations']['confirmation-owner'])

    ##################################################################################################################################################
    # test_run_failures_and_cleanupメソッド
    # 正常・差分・読取不能・途中失敗・回収失敗を区別し、前回の結果を流用しない。
    ##################################################################################################################################################
    def test_run_failures_and_cleanup(self):
        from confirmation.recovery import confirmation_operations
        for mode in ('normal', 'different', 'old', 'unreadable', 'interrupted', 'cleanup', 'owner', 'retained'):
            created = []
            owner = 'a'*32

            ##########################################################################################################################################
            # call 関数
            # APIの状態を作成・削除順に模擬する。
            ##########################################################################################################################################
            def call(*args, **kwargs):
                if args[:2] == ('get', 'storageclass'):
                    value = {'reclaimPolicy': 'Retain' if mode == 'retained' else 'Delete', 'provisioner': 'rook-ceph.cephfs.csi.ceph.com'}
                elif args[:2] == ('get', 'pv'):
                    value = {'items': []}
                elif args[0] == 'create':
                    value = json.loads(kwargs['data'])
                    created.append(value)
                    if mode == 'interrupted' and value['kind'] == 'Pod': raise OSError('fixture')
                elif 'exec' in args:
                    if mode == 'unreadable': return SimpleNamespace(stdout=b'{broken')
                    phase = args[-2]
                    checks = dict.fromkeys(('save', 'images', 'password', 'signature', 'decode', 'boundaries', 'audience') if phase == 'save' else ('persisted',), True)
                    if mode == 'different': checks[next(iter(checks))] = False
                    value = {'run': 'b'*32 if mode == 'old' else owner, 'phase': phase, 'checks': checks}
                elif 'get' in args and '-o' in args and args[-1] == 'json':
                    value = {'metadata': {'annotations': {'confirmation-owner': 'b'*32 if mode == 'owner' else owner}}}
                else:
                    return SimpleNamespace(stdout=b'')
                return SimpleNamespace(stdout=json.dumps(value).encode())
            with tempfile.TemporaryDirectory() as folder, self.subTest(mode=mode), patch.object(confirmation_operations, 'private_json', side_effect=lambda path: json.loads(path.read_text(encoding='utf8'))), patch.object(subject.uuid, 'uuid4', return_value=SimpleNamespace(hex=owner)), patch.object(subject, 'kubectl', side_effect=call), patch.object(subject, 'remember') as remember, patch.object(subject, 'cleanup', side_effect=OSError() if mode == 'cleanup' else None) as cleanup:
                if mode in ('unreadable', 'interrupted', 'cleanup', 'owner', 'retained'):
                    with self.assertRaises((OSError, ValueError, subject.SetupError)):
                        subject.run(Path(folder))
                else:
                    self.assertEqual({'W01-18': mode == 'normal'}, subject.run(Path(folder)))
                if mode == 'retained':
                    remember.assert_not_called()
                    cleanup.assert_not_called()
                else:
                    cleanup.assert_called_once()
                if mode == 'normal':
                    self.assertEqual(2, sum(row['kind'] == 'Pod' for row in created))

    ##################################################################################################################################################
    # test_positive_path_failure_is_unknownメソッド
    # 公開経路が止まった場合の無応答を拒否成功へ変換しない。
    ##################################################################################################################################################
    def test_positive_path_failure_is_unknown(self):
        import urllib.request
        from confirmation.configuration import confirmation_homepage
        with patch.object(confirmation_homepage, 'kubectl', return_value=SimpleNamespace(stdout=b'{"spec":{"clusterIP":"192.0.2.1"}}')), patch.object(urllib.request, 'build_opener') as opener:
            opener.return_value.open.side_effect = TimeoutError()
            self.assertEqual({'W01-13': None}, confirmation_homepage.direct_denied({'network': {'service_ips': {'homepage': '192.0.2.2'}}}))

    ##################################################################################################################################################
    # test_pending_volume_blocks_completion_and_retriesメソッド
    # 動的PVが残る時は記録を保持し、次回の不存在確認でだけ消す。
    ##################################################################################################################################################
    def test_pending_volume_blocks_completion_and_retries(self):
        from confirmation.recovery import confirmation_operations
        import time
        namespace = 'test-confirmation-' + 'a'*16
        for mode in ('remaining', 'unreadable', 'recovered'):
            with tempfile.TemporaryDirectory() as folder, self.subTest(mode=mode):
                state = Path(folder)
                pending = state / 'confirmation-homepage-cleanup.json'
                pending.write_text('{}')

                ######################################################################################################################################
                # read 関数
                # 名前空間はなくてもPVだけ残る状態を返す。
                ######################################################################################################################################
                def read(*args):
                    if args[:2] == ('get', 'namespace'): return SimpleNamespace(stdout=b'')
                    if mode == 'unreadable': raise OSError('fixture')
                    rows = [] if mode == 'recovered' else [{'spec': {'claimRef': {'namespace': namespace}}}]
                    return SimpleNamespace(stdout=json.dumps({'items': rows}).encode())
                with patch.object(confirmation_operations, 'private_json', return_value={'namespace': namespace}), patch.object(subject, 'kubectl', side_effect=read), patch.object(time, 'sleep'):
                    if mode == 'recovered': subject.finish(state)
                    else:
                        with self.assertRaises((OSError, subject.SetupError)): subject.finish(state)
                self.assertEqual(mode != 'recovered', pending.exists())

    ##################################################################################################################################################
    # test_lf_inspectionメソッド
    # 登録テキストのCRLFは拒否し、改行変換で検証値が変わらないLFを通す。
    ##################################################################################################################################################
    def test_lf_inspection(self):
        from validate.validate_publication import inspect
        import hashlib
        for extension in ('py', 'cjs', 'mjs', 'js', 'css', 'html', 'properties', 'yml', 'md'):
            data = b'fixture: value\n'
            self.assertEqual([], inspect('fixture.' + extension, data))
            self.assertIn('crlf-text', inspect('fixture.' + extension, data.replace(b'\n', b'\r\n')))
            self.assertEqual(hashlib.sha256(data).digest(), hashlib.sha256(data.replace(b'\r\n', b'\n')).digest())
