######################################################################################################################################################
# ファイル   : test_app_settings_layout.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""アプリ専用の入力の配置と更新経路を照合する。"""
from pathlib import Path
import unittest
import yaml
from versions import version_catalog


######################################################################################################################################################
# AppSettingsLayoutTestsクラス
# 旧参照・入力の置き忘れ・更新対象の欠落を検出する。
######################################################################################################################################################
class AppSettingsLayoutTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_no_old_settings_referencesメソッド
    # 公開原本と検査から、全体設定へ戻る古い参照を検出する。
    ##################################################################################################################################################
    def test_no_old_settings_references(self):
        root = version_catalog.ROOT
        names = ('homepage.yml', 'homepage-hosts.yml', 'minecraft-jars.lock.json', 'minecraft-presentation.yml', 'rook-scripts.lock.json')
        old = tuple('/'.join(('platforms', 'settings', name)) for name in names)
        paths = set(version_catalog.files(root))
        paths.update((root / 'platforms/setup/validate').rglob('*.py'))
        paths.add(root / version_catalog.LOCK)
        problems = []
        for path in sorted(paths):
            text = path.read_text(encoding='utf8').replace('\\', '/')
            if any(name in text for name in old):
                problems.append(path.relative_to(root).as_posix())
        self.assertEqual([], problems)
        for name in names:
            self.assertFalse((root / 'platforms/settings' / name).exists())
        self.assertTrue((root / 'platforms/kubernetes/apps/homepage/settings/homepage.yml').is_file())
        self.assertFalse(list((root / 'platforms').rglob('homepage-hosts.yml')))
        for name in ('minecraft-jars.lock.json', 'minecraft-presentation.yml'):
            self.assertTrue((root / 'platforms/kubernetes/apps/minecraft/settings' / name).is_file())

    ##################################################################################################################################################
    # test_generated_locks_and_proposal_pathsメソッド
    # 台帳の同期先が新配置を使い、PRの登録範囲にも含まれる。
    ##################################################################################################################################################
    def test_generated_locks_and_proposal_paths(self):
        root = version_catalog.ROOT
        expected = {'platforms/kubernetes/apps/minecraft/settings/minecraft-jars.lock.json': 'minecraft', 'platforms/kubernetes/apps/rook-ceph/rook-scripts.lock.json': 'rook_scripts'}
        self.assertEqual(expected, version_catalog.GENERATED)
        workflow = yaml.safe_load((root / '.github/workflows/version-proposal.yml').read_text(encoding='utf8'))
        pr = next(step for step in workflow['jobs']['propose']['steps'] if step.get('uses', '').startswith('peter-evans/create-pull-request@'))
        allowed = pr['with']['add-paths'].splitlines()
        for name in expected:
            self.assertTrue(any(name.startswith(prefix.rstrip('/') + '/') for prefix in allowed))


if __name__ == '__main__':
    unittest.main()
