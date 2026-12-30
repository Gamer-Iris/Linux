######################################################################################################################################################
# ファイル   : test_optional_services.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import importlib.util,itertools,unittest,tempfile,shutil,json
import os
import time
from unittest.mock import patch
from pathlib import Path
spec=importlib.util.spec_from_file_location('maintenance.optional_services',(Path(__file__).resolve().parents[4] / 'platforms/setup/maintenance/optional_services.py'));m=importlib.util.module_from_spec(spec);spec.loader.exec_module(m)


######################################################################################################################################################
# TemporaryWorkspaceクラス
# Windowsの一時的な削除拒否だけを最長1秒待ち、解除されなければ検査を失敗させる。
######################################################################################################################################################
class TemporaryWorkspace(tempfile.TemporaryDirectory):
    ##################################################################################################################################################
    # cleanupメソッド
    # 検査内容は再実行せず、この検査が作った一時領域の削除だけを待つ。
    ##################################################################################################################################################
    def cleanup(self):
        for attempt in range(21):
            try:
                return super().cleanup()
            except PermissionError as error:
                if os.name != 'nt' or getattr(error, 'winerror', None) not in (5, 32) or attempt == 20:
                    raise
                time.sleep(0.05)


######################################################################################################################################################
# OptionalTestsクラス
# 機能の無効化と再生成が、必要なアプリや既存の暗号化値を壊さないことを確認する。
######################################################################################################################################################
class OptionalTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_cleanup_rejects_persistent_errorsメソッド
    # 一時拒否は削除だけを再試行し、継続する拒否と別のエラーは隠さない。
    ##################################################################################################################################################
    def test_cleanup_rejects_persistent_errors(self):
        workspace = TemporaryWorkspace()
        denied = PermissionError('synthetic-sharing-violation')
        denied.winerror = 32
        try:
            with patch.object(os, 'name', 'nt'), patch.object(time, 'sleep'), patch.object(tempfile.TemporaryDirectory, 'cleanup', side_effect=[denied, None]) as cleanup:
                workspace.cleanup()
                self.assertEqual(2, cleanup.call_count)
            with patch.object(os, 'name', 'nt'), patch.object(time, 'sleep'), patch.object(tempfile.TemporaryDirectory, 'cleanup', side_effect=denied) as cleanup:
                with self.assertRaises(PermissionError):
                    workspace.cleanup()
                self.assertEqual(21, cleanup.call_count)
            with patch.object(tempfile.TemporaryDirectory, 'cleanup', side_effect=OSError('permanent')) as cleanup:
                with self.assertRaises(OSError):
                    workspace.cleanup()
                self.assertEqual(1, cleanup.call_count)
        finally:
            workspace.cleanup()

    ##################################################################################################################################################
    # test_render_all_combinations_preserves_generated_credentialsメソッド
    # 再生成後も有効な機能の暗号化値と監視requestsを保つことを確かめる。
    ##################################################################################################################################################
    def test_render_all_combinations_preserves_generated_credentials(self):
        import yaml,sys
        root=Path(__file__).resolve().parents[4]
        sys.path.insert(0,str(root / 'platforms/setup'))
        spec=importlib.util.spec_from_file_location('renderer',(Path(__file__).resolve().parents[4] / 'platforms/setup/bootstrap/render_environment.py'))
        renderer=importlib.util.module_from_spec(spec);spec.loader.exec_module(renderer)
        settings=yaml.safe_load(((Path(__file__).resolve().parents[4] / 'platforms/settings/settings_secret_template.yml')).read_text(encoding='utf-8'))
        settings['nodes']['control_plane'][0]['ip']='192.168.11.101'
        for index, node in enumerate(settings['nodes']['proxmox'], 1): node['ip'] = '192.0.2.' + str(index)
        settings['safety']['protected_hosts'] = [{'name':'TrueNAS-401','ip':'192.0.2.40','probe_port':445}]
        from validate.crosscutting.test_validate_settings import valid_settings
        settings['cloudflare']['hostnames'] = valid_settings()['cloudflare']['hostnames']
        for bits in itertools.product((False,True),repeat=3):
            flags=dict(zip(('cloudflare','discord','smb'),bits))
            with self.subTest(flags=flags),TemporaryWorkspace() as tmp:
                target=Path(tmp);shutil.copytree(root/'platforms/kubernetes',target/'platforms/kubernetes');(target/'platforms/settings').mkdir();shutil.copy((Path(__file__).resolve().parents[4] / 'platforms/kubernetes/apps/homepage/settings/homepage.yml'),target/'platforms/kubernetes/apps/homepage/settings/homepage.yml')
                (target/'platforms/setup/maintenance').mkdir(parents=True)
                shutil.copyfile((Path(__file__).resolve().parents[4] / 'platforms/setup/maintenance/optional-baseline.json'),target/'platforms/setup/maintenance/optional-baseline.json')
                credential=target/'platforms/kubernetes/apps/secrets/cloudflare-secret.yml'
                credential.parent.mkdir(exist_ok=True)
                sentinel={'apiVersion':'bitnami.com/v1alpha1','kind':'SealedSecret','metadata':{'name':'cloudflare-secret','namespace':'cloudflare'},'spec':{'encryptedData':{'token':'synthetic-ciphertext-marker'}}}
                credential.write_text(yaml.safe_dump(sentinel),encoding='utf-8')
                settings['features']=flags
                with patch.object(renderer,'ROOT',target),patch.object(renderer,'load_settings',return_value=settings),patch.object(sys,'argv',['render','fixture']),patch.dict(sys.modules,{'maintenance.optional_services':m}),patch('builtins.print'):
                    with patch.dict(os.environ, LINUX_SETUP_ORCHESTRATED='1'), patch('orchestrate.write_generated') as save:
                        renderer.main()
                        outputs = save.call_args.args[0]
                        self.assertEqual(sentinel, yaml.safe_load(credential.read_text(encoding='utf-8')))
                    renderer.main();renderer.main()
                    for path, content in outputs.items():
                        self.assertEqual(content, path.read_bytes(), str(path.relative_to(target)))
                    if not flags['cloudflare']:
                        self.assertEqual(b'# Disabled by features in settings.\n', outputs[credential])
                    else:
                        cloud = target/'platforms/kubernetes/apps/cloudflare'
                        self.assertEqual(flags['smb'], 'navidrome-service.' in (cloud/'cloudflare-deployment.yml').read_text(encoding='utf-8'))
                        self.assertEqual(flags['smb'], 'navidrome' in (cloud/'public-egress.yml').read_text(encoding='utf-8'))
                after=yaml.safe_load(credential.read_text(encoding='utf-8'))
                self.assertEqual(sentinel if flags['cloudflare'] else None,after)
                monitor=yaml.safe_load((target/'platforms/kubernetes/apps/monitoring/values.yml').read_text(encoding='utf-8'))
                self.assertEqual('2Gi',monitor['prometheus']['prometheusSpec']['resources']['requests']['memory'])
                self.assertEqual('512Mi',monitor['grafana']['resources']['requests']['memory'])

    ##################################################################################################################################################
    # test_real_manifests_all_combinationsメソッド
    # 実manifestへ機能フラグを適用した結果が文書フィルタの判定と一致することを確かめる。
    ##################################################################################################################################################
    def test_real_manifests_all_combinations(self):
        import yaml
        root=Path(__file__).resolve().parents[4]
        for bits in itertools.product((False,True),repeat=3):
            flags=dict(zip(('cloudflare','discord','smb'),bits))
            with self.subTest(flags=flags),TemporaryWorkspace() as tmp:
                target=Path(tmp);shutil.copytree(root/'platforms/kubernetes',target/'platforms/kubernetes');(target/'platforms/settings').mkdir();shutil.copy((Path(__file__).resolve().parents[4] / 'platforms/kubernetes/apps/homepage/settings/homepage.yml'),target/'platforms/kubernetes/apps/homepage/settings/homepage.yml')
                m.apply(target,{'features':flags})
                docs=[]
                for path in (target/'platforms/kubernetes').rglob('*.yml'):
                    if path.name!='values.yml':docs.extend(x for x in yaml.safe_load_all(path.read_text(encoding='utf-8')) if isinstance(x,dict))
                self.assertEqual(docs,m.filter_documents(docs,flags))
                self.assertTrue(any(x.get('metadata',{}).get('name')=='homepage' for x in docs))

    ##################################################################################################################################################
    # test_music_disabled_authenticationメソッド
    # 音楽の設定がなくても退避用の共有と管理者の認証を照合する。
    ##################################################################################################################################################
    def test_music_disabled_authentication(self):
        from confirmation.run import confirmation_collect as collect, confirmation_automatic as auto, confirmation_records as records
        from confirmation.configuration import confirmation_credentials as auth
        from validate.security.test_credentials import fixture
        from unittest.mock import Mock
        before, settings = fixture(), fixture()
        for data in (before, settings):
            data.pop('smb', None)
            data['applications'].pop('navidrome', None)
        before['backup']['smb_password'] = 'synthetic-old'
        self.assertNotIn('music', collect.configuration(settings))
        active = fixture()
        active['features']['smb'] = True
        with patch.object(collect, 'smb_auth', return_value='a' * 64) as read:
            tasks = collect.configuration(active, Path('.'))
            self.assertIn('music', tasks)
            self.assertEqual('a' * 64, tasks['backup_sample']())
            read.assert_called_once_with(active, collect.share(active, backup=True), Path('.'), sample=True)
        with patch.object(auth, 'Remote', return_value=Mock(hosts={})), patch.object(auth, 'pair', return_value=True), patch.object(auth, 'forward'):
            checks = auth.probe(before, settings)
            self.assertNotIn('O02-16', checks)
            self.assertTrue(checks['O02-17'])
        with patch('core.operations_runtime.Remote', return_value=Mock(hosts={})), patch.object(auto, 'read', return_value={}), patch.object(records, 'storage', return_value=(None, None)), patch.object(records, 'save') as save:
            with patch.object(collect, 'smb_auth', side_effect=[True, False]) as check:
                auto.rotation_checks(before, settings, Path('.'), checks)
                self.assertEqual({'backup': True}, save.call_args.args[-1]['checks'])
                self.assertEqual(2, check.call_count)
                for call in check.call_args_list:
                    self.assertEqual(settings['backup']['smb_server'], call.args[1]['ip'])
        with patch.object(auto, 'fresh', return_value=True), patch('confirmation.recovery.confirmation_operations.probe', return_value={}):
            self.assertEqual('対象なし', auto.post(settings, Path('.'), 'rotate-passwords', 0, {})['O02-16'])
        with patch.object(collect, 'smb_auth', side_effect=[True, False, None]) as read:
            for status in (True, False, None):
                result = collect.service_auth(settings, None, Path('.'), ['O13-08'])
                self.assertIs(status, result['O13-08'])
                self.assertEqual(settings['backup']['smb_share'], read.call_args.args[1]['share'])
        with tempfile.TemporaryDirectory() as directory, patch.object(collect, 'Remote') as remote, patch.object(collect, 'cleanup_smb'):
            state = Path(directory)
            (state / 'cluster-uid').write_text('a' * 36)
            sample = collect.configuration(settings, state)['backup_sample']
            for raw in (b'a'*64 + b'  -', b'OK', b'DENIED', b''):
                remote.return_value.run.return_value.stdout = raw
                if raw.startswith(b'a'):
                    self.assertEqual('a'*64, sample())
                else:
                    with self.assertRaises(collect.SetupError):
                        sample()
                (state / 'confirmation-compare-smb.json').unlink()

    ##################################################################################################################################################
    # test_music_weeklyメソッド
    # 音楽を使わない週だけ専用の試験を対象外にすることを確かめる。
    ##################################################################################################################################################
    def test_music_weekly(self):
        from confirmation.run import confirmation_automatic as auto
        from confirmation.run.confirmation_weekly_proof import MUSIC
        with patch('confirmation.recovery.confirmation_cleanup.cleanup'), patch('confirmation.run.confirmation_readonly.services', return_value={'K04-01': True}) as check, patch('confirmation.external.confirmation_screen.login_only', return_value={}):
            values = auto.observe({'features': {'smb': False}}, Path('.'), extended=False, selection=MUSIC | {'K04-01'})
            self.assertEqual({'W03-01': '対象なし', 'K02-03': '対象なし', 'K04-01': 'OK'}, values)
            values = auto.observe({'features': {'smb': True}}, Path('.'), extended=False, selection=MUSIC)
            self.assertEqual({'W03-01': '未確認', 'K02-03': '未確認'}, values)
            self.assertEqual(2, check.call_count)

    ##################################################################################################################################################
    # test_all_eight_combinationsメソッド
    # 任意機能ごとの削除対象を確認し、Homepageは常に残ることを確かめる。
    ##################################################################################################################################################
    def test_all_eight_combinations(self):
        docs=[{'kind':kind,'metadata':{'name':name,'namespace':ns}} for kind,name,ns in [('Application','cloudflare','argocd'),('SealedSecret','cloudflare-secret','cloudflare'),('Application','navidrome','argocd'),('PersistentVolume','navidrome-music-pv',''),('PersistentVolumeClaim','navidrome-music-pvc','navidrome'),('SealedSecret','navidrome-smb-secret','navidrome'),('SealedSecret','alertmanager-discord-secret','monitoring'),('Application','homepage','argocd')]]
        for bits in itertools.product((False,True),repeat=3):
            flags=dict(zip(('cloudflare','discord','smb'),bits))
            with self.subTest(flags=flags):
                names={d['metadata']['name'] for d in m.filter_documents(docs,flags)}
                self.assertIn('homepage',names)
                for flag,name in [('cloudflare','cloudflare'),('cloudflare','cloudflare-secret'),('smb','navidrome'),('smb','navidrome-music-pv'),('smb','navidrome-music-pvc'),('smb','navidrome-smb-secret'),('discord','alertmanager-discord-secret')]:self.assertEqual(flags[flag],name in names)
