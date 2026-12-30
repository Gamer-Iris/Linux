######################################################################################################################################################
# ファイル   : test_confirmation_scenarios.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""項目と実行する隔離検査の対応が存在することを確認する。"""
import ast
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from confirmation.run import confirmation_scenarios as scenarios


######################################################################################################################################################
# ScenarioTestsクラス
# 欠落やskipを機械的な合格に置き換えない。
######################################################################################################################################################
class ScenarioTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_every_target_existsメソッド
    # 文字列だけの対応ではなく実在するテストメソッドを照合する。
    ##################################################################################################################################################
    def test_every_target_exists(self):
        actual = set()
        for path in (scenarios.HERE / 'validate').rglob('test_*.py'):
            for node in ast.parse(path.read_text(encoding='utf-8')).body:
                if isinstance(node, ast.ClassDef):
                    actual.update('validate.' + path.relative_to(scenarios.HERE / 'validate').with_suffix('').as_posix().replace('/', '.') + '.' + node.name + '.' + child.name for child in node.body if isinstance(child, ast.FunctionDef))
        self.assertFalse({name for key, value in {**scenarios.SCENARIOS, **scenarios.EXERCISES}.items() for name in (value if isinstance(value, tuple) else (value,))} - actual)

    ##################################################################################################################################################
    # test_missing_target_never_passesメソッド
    # 読み込めなかった検査をNGにする。
    ##################################################################################################################################################
    def test_missing_target_never_passes(self):
        with patch.dict(scenarios.SCENARIOS, {'test': 'module_that_does_not_exist.test'}):
            self.assertEqual(scenarios.run(['test'])['test']['status'], 'NG')


if __name__ == '__main__':
    unittest.main()
