######################################################################################################################################################
# ファイル   : test_version_lock.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""The release lock must be stable across reruns and never copy secrets to rollback."""
import importlib.util
import json
from pathlib import Path
import tempfile
import unittest
import yaml

spec=importlib.util.spec_from_file_location('core.version_lock',(Path(__file__).resolve().parents[4] / 'platforms/setup/core/version_lock.py'))
version_lock=importlib.util.module_from_spec(spec)
spec.loader.exec_module(version_lock)


######################################################################################################################################################
# VersionLockTestsクラス
# 版ロックの整合性と再適用時の保護を確認する。
######################################################################################################################################################
class VersionLockTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_initial_matching_versions_receive_timestampメソッド
    # 採用版と一致する雛形でも初回の照合日時を記録し、再実行は書き換えない。
    ##################################################################################################################################################
    def test_initial_matching_versions_receive_timestamp(self):
        with tempfile.TemporaryDirectory() as directory:
            settings = Path(directory) / 'settings.yml'
            rollback = Path(directory) / 'rollback.yml'
            source = (version_lock.LOCK.parent / 'settings_secret_template.yml').read_bytes()
            settings.write_bytes(source)
            self.assertTrue(version_lock.apply(settings, rollback))
            data = yaml.safe_load(settings.read_text(encoding='utf-8'))
            self.assertEqual(version_lock.read_lock()['reviewed_at'], data['versions']['resolved_at'])
            self.assertFalse(rollback.exists())
            before = settings.read_bytes()
            self.assertFalse(version_lock.apply(settings, rollback))
            self.assertEqual(before, settings.read_bytes())

    ##################################################################################################################################################
    # test_initial_template_and_rollback_rolesメソッド
    # 雛形は採用版、未構築のrollbackは空で、架空の復元版を作らないことを確かめる。
    ##################################################################################################################################################
    def test_initial_template_and_rollback_roles(self):
        lock = version_lock.read_lock()
        for name in ('settings_secret_template.yml',):
            data = yaml.safe_load((version_lock.LOCK.parent / name).read_text(encoding='utf-8'))
            self.assertEqual(lock['kubernetes'], {key: data['kubernetes'][key] for key in lock['kubernetes']})
        rollback = yaml.safe_load((version_lock.LOCK.parent / 'versions_rollback.yml').read_text(encoding='utf-8'))
        self.assertEqual({'available': False, 'previous_commit': None, 'kubernetes': {}, 'versions': {}}, rollback)
        self.assertEqual('.'.join(lock['kubernetes']['version'].split('.')[:2]), lock['kubernetes']['version_minor'])
        self.assertEqual(lock['kubernetes']['version'] + '-1.1', lock['kubernetes']['package_version'])

    ##################################################################################################################################################
    # test_second_apply_does_not_rewrite_reviewed_settingsメソッド
    # 同じ版の再適用は設定を書き換えず、不要なrollbackを作らないことを確かめる。
    ##################################################################################################################################################
    def test_second_apply_does_not_rewrite_reviewed_settings(self):
        with tempfile.TemporaryDirectory() as directory:
            settings=Path(directory)/'settings.yml';rollback=Path(directory)/'rollback.yml'
            settings.write_text('kubernetes: {}\nversions: {}\n',encoding='utf-8')
            self.assertTrue(version_lock.apply(settings,rollback))
            data=yaml.safe_load(settings.read_text(encoding='utf-8'))
            data['versions']['compatibility_reviewed']=True
            settings.write_text(yaml.safe_dump(data),encoding='utf-8')
            before=settings.read_bytes()
            self.assertFalse(version_lock.apply(settings,rollback))
            self.assertEqual(before,settings.read_bytes())
            self.assertFalse(rollback.exists())

    ##################################################################################################################################################
    # test_changed_version_preserves_only_reviewed_version_dataメソッド
    # rollbackへ秘密を写さず、版の不一致を確認済みフラグで通せないことを確かめる。
    ##################################################################################################################################################
    def test_changed_version_preserves_only_reviewed_version_data(self):
        with tempfile.TemporaryDirectory() as directory:
            settings=Path(directory)/'settings.yml';rollback=Path(directory)/'rollback.yml'
            settings.write_text('password: SYNTHETIC_ONLY\nkubernetes: {version_minor: "1.30"}\nversions: {compatibility_reviewed: true}\n',encoding='utf-8')
            version_lock.apply(settings,rollback)
            self.assertNotIn('SYNTHETIC_ONLY',rollback.read_text(encoding='utf-8'))
            updated = yaml.safe_load(settings.read_text(encoding='utf-8'))
            self.assertNotIn('compatibility_reviewed', updated['versions'])
            self.assertTrue(version_lock.compatible(updated))
            updated['versions']['calico'] = 'v0.0.0'
            updated['versions']['compatibility_reviewed'] = True
            self.assertFalse(version_lock.compatible(updated))
            for changed, reviewed in ((False, True), (True, False)):
                data = yaml.safe_load(settings.read_text(encoding='utf-8'))
                data['versions'].pop('resolved_at')
                data['versions']['compatibility_reviewed'] = reviewed
                if changed:
                    data['versions']['calico'] = 'v0.0.0'
                settings.write_text(yaml.safe_dump(data), encoding='utf-8')
                saved = rollback.read_bytes()
                self.assertTrue(version_lock.apply(settings, rollback))
                self.assertEqual(saved, rollback.read_bytes())

    ##################################################################################################################################################
    # test_minecraft_manifest_matches_jar_lockメソッド
    # 両サーバーのPaper版・buildがJARロックと一致し、LEVELを追加しないことを確かめる。
    ##################################################################################################################################################
    def test_minecraft_manifest_matches_jar_lock(self):
        root=Path(__file__).resolve().parents[4]
        paper=json.loads(((Path(__file__).resolve().parents[4] / 'platforms/kubernetes/apps/minecraft/settings/minecraft-jars.lock.json')).read_text(encoding='utf-8'))['paper']
        manifest=((Path(__file__).resolve().parents[4] / 'platforms/kubernetes/apps/minecraft/minecraft-deployment.yml')).read_text(encoding='utf-8')
        servers=0
        for document in yaml.safe_load_all(manifest):
            if not document or document.get('kind')!='Deployment' or 'server' not in document['metadata']['name']:continue
            env={item['name']:item.get('value') for item in document['spec']['template']['spec']['containers'][0]['env']}
            self.assertEqual(paper['version'],env['VERSION'])
            self.assertEqual(str(paper['build']),env['PAPER_BUILD'])
            # ワールド名は既定のworldで固定する。LEVELを足すと空の別ワールドで起動する。
            self.assertNotIn('LEVEL',env)
            servers+=1
        self.assertEqual(2,servers)

if __name__=='__main__':unittest.main()
