######################################################################################################################################################
# ファイル   : test_confirmation_receipts.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""PC記録の正常・差分・欠落・中断・清掃を接続なしで検査する。"""
import copy
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch, Mock

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from confirmation.run import confirmation_receipts as trial


######################################################################################################################################################
# fixture 関数
# 実在しない機器識別子と検証値で完了記録を組み立てる。
######################################################################################################################################################
def fixture(kind):
    value = dict(schema=1, kind=kind, run='test-' + 'a'*32, commit='a'*40, started_at='2026-01-01T00:00:00+00:00', completed_at='2026-01-01T01:00:00+00:00', complete=True, hosts=list(trial.HOSTS))
    if kind == 'precheck':
        value['checks'] = [dict(id=key, prerequisite=text, status='OK') for key, text in trial.CHECKS.items()]
    else:
        value['fingerprints'] = {name: 'SHA256:' + chr(65+i)*43 for i, name in enumerate(trial.HOSTS)}
    if kind == 'keys':
        value.update(copies_verified=1, connections_verified=dict.fromkeys(trial.HOSTS, True), server_private_absent=True)
    if kind == 'teardown':
        value.update(cluster_uid='11111111-1111-4111-8111-111111111111', machine_ids={name: str(i)*64 for i, name in enumerate(trial.HOSTS[:6])}, steps_total=30, steps_completed=30)
    return value


######################################################################################################################################################
# ReceiptTestsクラス
# 原本の不足も合成した完全形式も同じ公開入口で判定する。
######################################################################################################################################################
class ReceiptTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_automatic_protection_belongs_after_teardownメソッド
    # 構築後の保護確認だけを使い、古い版・古い日時・読取り失敗を拒否する。
    ##################################################################################################################################################
    def test_automatic_protection_belongs_after_teardown(self):
        value = fixture('teardown')
        row = dict(id='H02-01', result='OK', at='2026-01-02T00:00:00Z', commit='a'*40)
        with patch.object(trial, 'private_json', return_value=value), patch('confirmation.run.confirmation_results.latest', return_value=[row]) as latest, patch('confirmation.run.confirmation_automatic.revision', return_value='a'*40):
            self.assertTrue(trial.protected_after(Path('.'), Path('receipt'), value['run']))
            for change in (dict(result='NG'), dict(commit='b'*40), dict(at='2025-12-31T00:00:00Z')):
                latest.return_value = [dict(row, **change)]
                self.assertFalse(trial.protected_after(Path('.'), Path('receipt'), value['run']))
            latest.side_effect = OSError('fixture')
            self.assertFalse(trial.protected_after(Path('.'), Path('receipt'), value['run']))

    ##################################################################################################################################################
    # test_five_paths_for_every_receiptメソッド
    # 各記録で五経路を通し、清掃失敗後の再開も確かめる。
    ##################################################################################################################################################
    def test_five_paths_for_every_receipt(self):
        for kind in ('keys', 'precheck', 'teardown'):
            for case in ('normal', 'different', 'unreadable', 'interrupted', 'cleanup'):
                with self.subTest(kind=kind, case=case), tempfile.TemporaryDirectory() as folder:
                    state = Path(folder)
                    path = state / 'receipt.json'
                    value = fixture(kind)
                    current = dict(cluster_uid='22222222-2222-4222-8222-222222222222', machine_ids=value.get('machine_ids', {}), fingerprints=copy.deepcopy(value.get('fingerprints', {})))
                    if kind == 'teardown':
                        current['fingerprints'] = {name: 'SHA256:' + chr(75+i)*43 for i, name in enumerate(trial.HOSTS)}
                    current['authorized'] = {name: [fp] for name, fp in current['fingerprints'].items()}
                    if case == 'different':
                        if kind == 'precheck': value['checks'][0]['prerequisite'] = 'wrong'
                        elif kind == 'keys': current['fingerprints'][trial.HOSTS[0]] = 'SHA256:'+'z'*43
                        else: current['cluster_uid'] = value['cluster_uid']
                    path.write_text(json.dumps(value))
                    if case == 'unreadable': path.write_text('not-json')
                    with patch.object(trial, 'private_json', side_effect=lambda p: json.loads(p.read_text())), patch.object(trial, 'observe', return_value=current), patch.object(trial, 'absent', return_value=True), patch.object(trial, 'reject_old', return_value=True), patch.object(trial, 'precheck', wraps=trial.precheck) as precheck:
                        if case == 'interrupted':
                            if kind == 'precheck': precheck.side_effect = OSError('fixture')
                            else:
                                trial.observe.side_effect = OSError('fixture')
                        if case == 'cleanup':
                            with patch.object(Path, 'unlink', side_effect=PermissionError('fixture')), self.assertRaises(PermissionError):
                                trial.exercise({}, state, path, kind, value['run'], state, True)
                            self.assertTrue((state/'confirmation-pc-pending.json').exists())
                            trial.cleanup(state)
                        else:
                            result = trial.exercise({}, state, path, kind, value['run'], state, True)
                            self.assertEqual({row['status'] for row in result.values()}, {'OK' if case == 'normal' else 'NG' if case == 'different' else '未確認'})
                        self.assertFalse((state/'confirmation-pc-pending.json').exists())
                        self.assertTrue(path.exists())

    ##################################################################################################################################################
    # test_precheck_bijection_and_failureメソッド
    # 前提または検査の余り、欠落、重複、不合格を拒否する。
    ##################################################################################################################################################
    def test_precheck_bijection_and_failure(self):
        for case in ('extra', 'missing', 'duplicate', 'failed'):
            value = fixture('precheck')
            if case == 'extra': value['checks'].append(dict(id='other', prerequisite='other', status='OK'))
            elif case == 'missing': value['checks'].pop()
            elif case == 'duplicate': value['checks'][-1] = value['checks'][0]
            else: value['checks'][0]['status'] = 'NG'
            self.assertFalse(trial.precheck(value))

    ##################################################################################################################################################
    # test_missing_and_sensitive_or_partial_records_rejectedメソッド
    # 古い原本形式、秘密の混入、途中の記録、対象と日時の違いを拒否する。
    ##################################################################################################################################################
    def test_missing_and_sensitive_or_partial_records_rejected(self):
        for kind in ('keys', 'precheck', 'teardown'):
            for field, content in [('complete', False), ('hosts', []), ('run', 'wrong'), ('completed_at', '2099-01-01T00:00:00+00:00'), ('password', 'synthetic')]:
                value = fixture(kind)
                value[field] = content
                with self.assertRaises(trial.SetupError):
                    trial.validate(value, kind, 'test-'+'a'*32)
            value = fixture(kind)
            del value['completed_at']
            with self.assertRaises(trial.SetupError): trial.validate(value, kind, value['run'])

    ##################################################################################################################################################
    # test_live_readers_return_only_fingerprintsメソッド
    # 読取り命令を実行形式で模擬し、公開鍵本文は結果に返さない。
    ##################################################################################################################################################
    def test_live_readers_return_only_fingerprints(self):
        remote = Mock()
        remote.base.side_effect = lambda name: ['ssh', name]
        remote.run.return_value.stdout = b'absent'

        ##############################################################################################################################################
        # answer 関数
        # 指紋と機器の検証値だけを返す。
        ##############################################################################################################################################
        def answer(args):
            if args[0] == 'ssh-keygen':
                return SimpleNamespace(stdout=('256 SHA256:'+'Z'*43+' fixture').encode())
            return SimpleNamespace(stdout=(('a'*64) if 'machine-id' in args[-1] else '256 SHA256:'+'A'*43+' fixture\n256 SHA256:'+'Z'*43+' controller').encode())
        with patch.object(trial, 'Remote', return_value=remote), patch.object(trial, 'command', side_effect=answer), patch.object(trial, 'kubectl', return_value=SimpleNamespace(stdout=b'{"metadata":{"uid":"fixture"}}')):
            current = trial.observe({})
            self.assertEqual(set(current['fingerprints']), set(trial.HOSTS))
            self.assertTrue(trial.absent({}))
        script = remote.run.call_args.args[1]
        self.assertNotIn('rm ', script)
        self.assertEqual(script.count('then exit 1; fi'), 10)

    ##################################################################################################################################################
    # test_old_keys_bound_to_receipt_and_h03メソッド
    # 九台それぞれの旧鍵を検証してH03へ渡し、別の鍵は試さない。
    ##################################################################################################################################################
    def test_old_keys_bound_to_receipt_and_h03(self):
        value = fixture('teardown')
        with patch.object(Path, 'is_symlink', return_value=False), patch.object(Path, 'is_file', return_value=True), patch.object(Path, 'stat', return_value=SimpleNamespace(st_mode=0o600)), patch.object(trial, 'command') as cmd, patch.object(trial, 'old_key_rejected') as rejected:
            cmd.side_effect = [SimpleNamespace(stdout=raw) for name in trial.HOSTS for raw in (b'synthetic-public', ('256 '+value['fingerprints'][name]+' fixture').encode())]
            rejected.side_effect = lambda settings, key, number: {number: True}
            self.assertTrue(trial.reject_old({}, Path('fixture'), value['fingerprints']))
            self.assertEqual(rejected.call_count, 9)
            cmd.side_effect = [SimpleNamespace(stdout=b'synthetic'), SimpleNamespace(stdout=b'256 wrong fixture')]
            rejected.reset_mock()
            with self.assertRaises(trial.SetupError): trial.reject_old({}, Path('fixture'), value['fingerprints'])
            rejected.assert_not_called()

    ##################################################################################################################################################
    # test_rebuild_conditions_independentlyメソッド
    # 機器、旧鍵の残存、新鍵、拒否、保護対象を一つずつ崩す。
    ##################################################################################################################################################
    def test_rebuild_conditions_independently(self):
        for field in ('machine_ids', 'authorized', 'fingerprints', 'denied', 'protected'):
            with tempfile.TemporaryDirectory() as folder:
                state = Path(folder)
                value = fixture('teardown')
                current = dict(cluster_uid='22222222-2222-4222-8222-222222222222', machine_ids=copy.deepcopy(value['machine_ids']), fingerprints={name: 'SHA256:'+chr(75+i)*43 for i,name in enumerate(trial.HOSTS)})
                current['authorized'] = {name:[fp] for name,fp in current['fingerprints'].items()}
                if field == 'machine_ids': current[field][trial.HOSTS[0]] = 'changed'
                if field == 'authorized': current[field][trial.HOSTS[0]].append(value['fingerprints'][trial.HOSTS[1]])
                if field == 'fingerprints': current[field] = value[field]
                path = state/'receipt.json'
                path.write_text(json.dumps(value))
                with patch.object(trial,'private_json',side_effect=lambda p:json.loads(p.read_text())), patch.object(trial,'observe',return_value=current), patch.object(trial,'reject_old',return_value=field!='denied'):
                    result = trial.exercise({},state,path,'teardown',value['run'],state,field!='protected')
                number = 'R02-01' if field in ('machine_ids','protected') else 'R02-02'
                self.assertEqual(result[number]['status'],'NG')

    ##################################################################################################################################################
    # test_public_entry_receives_pc_recordメソッド
    # 公開入口が一般検査で代用せず、記録照合を結果へ結び付ける。
    ##################################################################################################################################################
    def test_public_entry_receives_pc_record(self):
        from core import automation_runtime
        from confirmation.run import confirmation_suite as suite
        with tempfile.TemporaryDirectory() as folder:
            home = Path(folder)
            path = home/'receipt.json'
            value = fixture('precheck')
            path.write_text(json.dumps(value))
            args = ['test','--group','operations','--phase','作り直し前','--item','R01-01','--pc-kind','precheck','--pc-receipt',str(path),'--pc-run',value['run'],'--output',str(home/'result.json')]
            with patch.dict(sys.modules,{'fcntl':SimpleNamespace(LOCK_EX=1,LOCK_NB=2,flock=lambda *a:None)}), patch.object(sys,'argv',args), patch.object(Path,'home',return_value=home), patch.object(automation_runtime,'load_settings',return_value={}), patch.object(automation_runtime,'require_controller'), patch.object(suite,'identity',return_value={'tools':'fixture'}), patch.object(suite,'run_group') as group, patch.object(trial,'private_json',side_effect=lambda p:json.loads(p.read_text())):
                with patch('confirmation.run.confirmation_results.save_latest'):
                    suite.main()
            result = json.loads((home/'result.json').read_text(encoding='utf8'))
            self.assertEqual(result['items']['R01-01']['status'],'OK')
            self.assertTrue(result['cleanup'])
            group.assert_not_called()


if __name__ == '__main__':
    unittest.main()
