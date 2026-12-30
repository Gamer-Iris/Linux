######################################################################################################################################################
# ファイル   : test_layout.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import unittest
from validate.validate_layout import misplaced
from validate.validate_layout import bracket_errors; from validate.validate_layout import frame_errors; from validate.validate_layout import indentation_errors


######################################################################################################################################################
# LayoutTestsクラス
# 枠と字下げの故障を検出し、文字列内も検査する。
######################################################################################################################################################
class LayoutTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_setup_filesメソッド
    # 直下への処理の追加だけを拒否し、担当フォルダと既存の入口は許可する。
    ##################################################################################################################################################
    def test_setup_files(self):
        for name in ('bootstrap.sh', 'host_baseline.py', 'extra', 'other.yml'):
            self.assertTrue(misplaced('platforms/setup/' + name))
        for name in ('setup.sh', 'operations.py', 'ansible.cfg', 'bootstrap/bootstrap.sh', 'teardown/host_baseline.py'):
            self.assertFalse(misplaced('platforms/setup/' + name))

    ##################################################################################################################################################
    # test_frame_mutationsメソッド
    # 罫線欠落・題名変更・枠内挿入を、それぞれ不合格にする。
    ##################################################################################################################################################
    def test_frame_mutations(self):
        frame = ['#' + '*' * 149, '# STEP010', '#' + '*' * 149]
        text = '\n'.join(frame)
        self.assertEqual([], frame_errors(text, [frame]))
        for changed in (text.replace('STEP010', 'STEP011'), '\n'.join(frame[:2]), text.replace('# STEP010', '# extra\n# STEP010')):
            self.assertTrue(frame_errors(changed, [frame]))

    ##################################################################################################################################################
    # test_indentation_and_literalsメソッド
    # 埋め込みのシェルやYAMLも、置いたファイルの単位で調べる。
    ##################################################################################################################################################
    def test_indentation_and_literals(self):
        self.assertEqual([2], indentation_errors('def f():\n   return 1\n', '.py'))
        self.assertEqual([], indentation_errors('def f():\n    return 1\n', '.py'))
        self.assertEqual([2], indentation_errors('s = """\n   value\n"""\n', '.py'))
        self.assertEqual([2], indentation_errors('a:\n   b: c\n', '.yml'))
        self.assertEqual([2], indentation_errors('a: |\n   value\n', '.yml'))
        self.assertEqual([2], indentation_errors('if true; then\n   echo yes\nfi\n', '.sh'))
        self.assertEqual([2], indentation_errors("cat <<'EOF'\n   value\nEOF\n", '.sh'))

        self.assertEqual([], indentation_errors('s = """\n    value\n"""\n', '.py'))
        self.assertEqual([], indentation_errors('a: |\n  value\n', '.yml'))
        self.assertEqual([], indentation_errors("cat <<'EOF'\n  value\nEOF\n", '.sh'))

    ##################################################################################################################################################
    # test_indentation_unitsメソッド
    # 言語別の幅、タブ、Javadocの飾りを判別する。
    ##################################################################################################################################################
    def test_indentation_units(self):
        for suffix in ('.py', '.java', '.ps1', '.bat', '.cmd'):
            self.assertEqual([2], indentation_errors('begin\n  value', suffix))
            self.assertEqual([], indentation_errors('begin\n    value', suffix))
        for suffix in ('', '.sh', '.json', '.j2', '.md', '.yml'):
            self.assertEqual([2], indentation_errors('begin\n\tvalue', suffix))
            self.assertEqual([], indentation_errors('begin\n  value', suffix))
        self.assertEqual([], indentation_errors('/**\n * text\n */', '.java'))
        self.assertEqual([2], indentation_errors('int n = a\n * b;', '.java'))

    ##################################################################################################################################################
    # test_continuation_indentメソッド
    # かっこに合わせた深すぎる段と、途中でずれた続きの行を検出する。
    ##################################################################################################################################################
    def test_continuation_indent(self):
        script = 'run: |\n  data = dict(first=1,\n    next=2)'
        self.assertEqual([], indentation_errors(script, '.yml'))
        self.assertEqual([3], indentation_errors(script.replace('    next', '        next'), '.yml'))
        self.assertEqual([], indentation_errors('- items:\n    - value', '.yml'))
        self.assertEqual([3], indentation_errors('cmd \\\n  first \\\n    next', '.sh'))
        self.assertEqual([2], indentation_errors('call(\n        arg);', '.java'))
        self.assertEqual([2], indentation_errors('def f():\n        pass', '.py'))

    ##################################################################################################################################################
    # test_yaml_indentationメソッド
    # 設定本文の空白や引用の折り返しと、実行コードの段を区別する。
    ##################################################################################################################################################
    def test_yaml_indentation(self):
        config = 'nginx.conf: |\n  http {\n      server {}\n  }'
        self.assertEqual([], indentation_errors(config, '.yml'))
        self.assertEqual([3], indentation_errors(config.replace('nginx.conf', 'run'), '.yml'))
        self.assertEqual([3], indentation_errors(config.replace('      server', '     server'), '.yml'))
        self.assertEqual([], indentation_errors('title: "a\\\n  b\\\n  c"', '.yaml'))
        self.assertEqual([3], indentation_errors('run: |\n  cmd \\\n  flag', '.yaml'))

    ##################################################################################################################################################
    # test_bracket_alignment_mutationsメソッド
    # 要素のずれ・開始行への詰め込み・閉じ括弧のずれを検出し、文字列は保持する。
    ##################################################################################################################################################
    def test_bracket_alignment_mutations(self):
        good = 'value = (\n    first,\n    second,\n)\n'
        self.assertEqual([], bracket_errors(good))
        for broken in (
            good.replace('    first', '        first'),
            good.replace('(\n    first', '(first'),
            good.replace('\n)', '\n    )'),
            good.replace('second,\n)', 'second,)'),
        ):
            self.assertTrue(bracket_errors(broken))
        self.assertEqual([], bracket_errors('value = (first, second)\n'))
        self.assertEqual([], bracket_errors('value = (\n    """line\n odd indent\n""",\n)\n'))
        nested = 'value = (\n    call(\n        first,\n    ),\n)\n'
        self.assertEqual([], bracket_errors(nested))
        self.assertTrue(bracket_errors(nested.replace('        first', '    first')))


if __name__ == '__main__':
    unittest.main()
