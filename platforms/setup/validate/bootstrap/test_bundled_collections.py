######################################################################################################################################################
# ファイル   : test_bundled_collections.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import json
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import patch
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from bootstrap import verify_collections as module


######################################################################################################################################################
# BundledCollectionTestsクラス
# 要求したcollectionが配布物にそろっていることの判定を確認する。
######################################################################################################################################################
class BundledCollectionTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_exact_bundles_pass_and_version_mutation_or_missing_bundle_failsメソッド
    # 一致は通し、版の改変・MANIFEST欠落・Ansible未導入を検出することを確かめる。
    ##################################################################################################################################################
    def test_exact_bundles_pass_and_version_mutation_or_missing_bundle_fails(self):
        requirements = yaml.safe_load((Path(module.__file__).resolve().parents[1] / 'requirements.yml').read_text(encoding='utf-8'))['collections']
        with tempfile.TemporaryDirectory() as tmp:
            base=Path(tmp)/'ansible_collections'
            for item in requirements:
                folder = base.joinpath(*item['name'].split('.'))
                folder.mkdir(parents=True)
                (folder / 'MANIFEST.json').write_text(json.dumps({'collection_info': {'version': item['version']}}), encoding='utf-8')
            distribution=types.SimpleNamespace(version='13.8.0',locate_file=lambda _:base)
            with patch.object(module.importlib.metadata, 'distribution', return_value=distribution):
                self.assertEqual(Path(tmp).resolve(),module.verify())
                manifest = base.joinpath(*requirements[0]['name'].split('.')) / 'MANIFEST.json'
                manifest.write_text('{"collection_info":{"version":"0.0.0"}}', encoding='utf-8')
                with self.assertRaises(SystemExit): module.verify()
                manifest.unlink()
                with self.assertRaises(SystemExit): module.verify()
            with patch.object(module.importlib.metadata, 'distribution', side_effect=module.importlib.metadata.PackageNotFoundError):
                with self.assertRaises(SystemExit): module.verify()


if __name__ == '__main__':
    unittest.main()
