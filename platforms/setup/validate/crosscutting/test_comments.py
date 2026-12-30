######################################################################################################################################################
# ファイル   : test_comments.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import unittest
from validate import validate_comments as comments

BLOCK = '#' * 150 + '\n# task 関数\n# 既存の値を変更せず返す。\n' + '#' * 150 + '\n'


######################################################################################################################################################
# CommentTestsクラス
# Python・shellの定義漏れを見つけ、文字列内の見かけの定義を数えないことを確認する。
######################################################################################################################################################
class CommentTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_python_removal_and_nested_definitionsメソッド
    # クラス・メソッド・入れ子関数の各説明を一つずつ消し、欠落した定義だけを検出する。
    ##################################################################################################################################################
    def test_python_removal_and_nested_definitions(self):
        blocks = [
            BLOCK.replace('task 関数', 'Exampleクラス'),
            ''.join('    ' + line[:146] + '\n' for line in BLOCK.replace('task 関数', 'methodメソッド').splitlines()),
            ''.join('        ' + line[:142] + '\n' for line in BLOCK.replace('task', 'nested').splitlines())
        ]
        parts = ['class Example:\n', '    def method(self):\n', '        def nested():\n            return 1\n        return nested()\n']
        source = ''.join(a + b for a, b in zip(blocks, parts))
        self.assertEqual([], comments.python_errors(source))
        for index, expected in enumerate(('Example', 'method', 'nested')):
            broken = ''.join(('' if i == index else a) + b for i, (a, b) in enumerate(zip(blocks, parts)))
            self.assertEqual([expected], [name for _, name in comments.python_errors(broken)])

    ##################################################################################################################################################
    # test_python_decorators_async_and_fake_comment_stringsメソッド
    # デコレーターより前の枠だけを認め、文字列中の枠を除外する。
    ##################################################################################################################################################
    def test_python_decorators_async_and_fake_comment_strings(self):
        task = 'async def task():\n    pass\n'
        self.assertEqual([], comments.python_errors(BLOCK + '@decorate\n' + task))
        self.assertTrue(comments.python_errors('@decorate\n' + BLOCK + task))
        for broken in (
            BLOCK.replace('task', 'other'), BLOCK.replace(' 関数', 'メソッド'),
            BLOCK[1:], BLOCK + '\n', BLOCK.replace('。', ''), BLOCK.replace('返す', '返します'),
            BLOCK.replace('返す', 'ディレクトリを返す'), BLOCK + BLOCK, '# 値を返す。\n'
        ):
            self.assertTrue(comments.python_errors(broken + task))
        self.assertTrue(comments.python_errors(BLOCK + 'def task():\n    """重複。"""\n    pass\n'))
        self.assertEqual([], comments.python_errors('"""使い方。"""\n\n\n' + BLOCK + task + 'print(__doc__)\n'))
        source = '"""\n' + BLOCK + '"""\ndef task():\n    pass\n'
        self.assertEqual(['task'], [name for _, name in comments.python_errors(source)])

    ##################################################################################################################################################
    # test_name_or_parameter_only_is_not_an_explanationメソッド
    # 関数名と@paramだけの囲みを、処理の説明として受け入れない。
    ##################################################################################################################################################
    def test_name_or_parameter_only_is_not_an_explanation(self):
        broken = BLOCK.replace('# 既存の値を変更せず返す。\n', '# @param なし\n')
        self.assertTrue(comments.python_errors(broken + 'def task():\n    pass\n'))
        self.assertTrue(comments.shell_errors(broken + 'task() { :; }\n'))

    ##################################################################################################################################################
    # test_shell_function_forms_and_comment_removalメソッド
    # shellの各宣言形式を確認し、説明の削除を検出する。
    ##################################################################################################################################################
    def test_shell_function_forms_and_comment_removal(self):
        for definition in ('task() { :; }', 'function task() { :; }', 'function task { :; }', 'task()\n{ :; }'):
            self.assertEqual([], comments.shell_errors(BLOCK + definition + '\n'))
            self.assertEqual(['task'], [name for _, name in comments.shell_errors(definition + '\n')])

    ##################################################################################################################################################
    # test_shell_nested_function_requires_its_own_explanationメソッド
    # 外側の説明だけで入れ子の関数まで合格にしない。
    ##################################################################################################################################################
    def test_shell_nested_function_requires_its_own_explanation(self):
        source = BLOCK.replace('task', 'outer') + 'outer() {\n  nested() { :; }\n}\n'
        self.assertEqual(['nested'], [name for _, name in comments.shell_errors(source)])
        corrected = source.replace('  nested()', ''.join('  ' + line[:148] + '\n' for line in BLOCK.replace('task', 'nested').splitlines()) + '  nested()')
        self.assertEqual([], comments.shell_errors(corrected))

    ##################################################################################################################################################
    # test_shell_heredoc_and_multiline_strings_are_not_definitionsメソッド
    # heredocや引用文字列内の関数・コメントを実shellの説明として数えない。
    ##################################################################################################################################################
    def test_shell_heredoc_and_multiline_strings_are_not_definitions(self):
        for opener, closer in (
            ("cat <<'END'", 'END'), ('cat <<"END"', 'END'), ('cat <<END', 'END'),
            ("cat <<-'END'", '\tEND'), ("value='", "'"), ('value="', '"')
        ):
            source = opener + '\nphantom() { :; }\n' + BLOCK + closer + '\nreal() { :; }\n'
            self.assertEqual(['real'], [name for _, name in comments.shell_errors(source)])
        source = 'cat <<A <<B\none() { :; }\nA\ntwo() { :; }\nB\n\n' + BLOCK.replace('task', 'real') + 'real() { :; }\n'
        self.assertEqual([], comments.shell_errors(source))

    ##################################################################################################################################################
    # test_shell_quotes_hashes_and_here_string_do_not_hide_later_functionメソッド
    # 引用符・値中の#・here-stringの後にある本物の関数も検査する。
    ##################################################################################################################################################
    def test_shell_quotes_hashes_and_here_string_do_not_hide_later_function(self):
        source = "value='literal # text'\nprintf '%s' \"${value#prefix}\"\ncat <<< 'value'\nreal() { :; }\n"
        self.assertEqual(['real'], [name for _, name in comments.shell_errors(source)])

    ##################################################################################################################################################
    # test_annotation_signature_and_return_mutationsメソッド
    # 引数の欠落・重複・順序違いと、戻り値の誤記を検出する。
    ##################################################################################################################################################
    def test_annotation_signature_and_return_mutations(self):
        source = '# @param a : 入力\n# @param b : 既定値\ndef f(a, b=0):\n    return a\n'
        self.assertEqual([], comments.annotation_errors(source))
        self.assertTrue(comments.annotation_errors('def f(value):\n    return value\n', True))
        decorated = '@staticmethod\n# @param value : 入力\ndef f(value):\n    return value\n'
        self.assertEqual([], comments.annotation_errors(decorated, True))
        self.assertTrue(comments.annotation_errors(decorated.replace('@param value', '@param wrong'), True))
        for changed in (
            source.replace('@param a', '@param b'),
            source.replace('# @param b : 既定値\n', ''),
            source.replace('f(a, b=0)', 'f(b, a=0)')
        ):
            self.assertTrue(comments.annotation_errors(changed))
        self.assertTrue(comments.annotation_errors('# @return bool : 成否\ndef f():\n    pass\n'))
        self.assertTrue(comments.annotation_errors('# @return bool : 成否\ndef f():\n    def inner():\n        return True\n'))
        self.assertEqual([], comments.annotation_errors('# @return なし\ndef f():\n    return None\n'))
        self.assertEqual([], comments.annotation_errors('# @return 値 : 生成値\ndef f():\n    yield 1\n'))

    ##################################################################################################################################################
    # test_java_and_shell_annotation_mutationsメソッド
    # 引数の順序違いとvoidの誤記を検出し、awkの位置表現を除外する。
    ##################################################################################################################################################
    def test_java_and_shell_annotation_mutations(self):
        java = '/** @param first 入力\n * @param second 出力 */\nvoid run(int first, int second) {}'
        self.assertEqual([], comments.java_annotation_errors(java))
        self.assertTrue(comments.java_annotation_errors(java.replace('@param first', '@param second')))
        self.assertTrue(comments.java_annotation_errors(java.replace('*/', '* @return 値\n */')))
        shell = '# @param $1 : 入力\n# @param $2 : 出力\nf() {\n echo "$1" "$2"\n}\n'
        self.assertEqual([], comments.shell_annotation_errors(shell))
        self.assertTrue(comments.shell_annotation_errors(shell.replace('@param $1', '@param $2')))
        self.assertEqual([], comments.shell_annotation_errors('f() {\n echo "$1"\n}\n'))
        self.assertTrue(comments.shell_annotation_errors('# @param なし\n# @return なし\nf() {\n return 1\n}\n'))
        self.assertEqual([], comments.shell_annotation_errors("# @param なし\nf() {\n awk '{print $2}' data\n}\n"))

    ##################################################################################################################################################
    # test_javascript_annotation_mutationsメソッド
    # 無名関数の引数と、文字列を返す関数の注釈を照合する。
    ##################################################################################################################################################
    def test_javascript_annotation_mutations(self):
        source = '// @param value : 入力\n// @return 値 : 結果\nfunction f(value) { return "text"; }'
        self.assertEqual([], comments.javascript_annotation_errors(source))
        self.assertTrue(comments.javascript_annotation_errors(source.replace('@param value', '@param other')))
        self.assertTrue(comments.javascript_annotation_errors(source.replace('return "text"', 'return')))
        anonymous = '// @param item : 要素\n// @return なし\nitems.forEach(function (item) { return; });'
        self.assertEqual([], comments.javascript_annotation_errors(anonymous))

    ##################################################################################################################################################
    # test_existing_descriptions_and_java_deletionメソッド
    # 単独の説明文字列、見出しだけの枠とJavaの説明削除を検出する。
    ##################################################################################################################################################
    def test_existing_descriptions_and_java_deletion(self):
        self.assertTrue(comments.python_errors('def f():\n    """Return the current result."""\n    return 1\n'))
        self.assertTrue(comments.shell_errors('# f 関数\nf() { :; }\n'))
        java = '/** 実行結果の取得 */\npublic int run() { return 1; }'
        self.assertEqual([], comments.java_explanation_errors(java))
        self.assertTrue(comments.java_explanation_errors(java.split('\n', 1)[1]))

    ##################################################################################################################################################
    # test_visible_widthメソッド
    # 表示の60字と61字、注釈、処理内の文字列を区別して確認する。
    ##################################################################################################################################################
    def test_visible_width(self):
        ok = 'あ' * 60
        long = ok + 'い'
        self.assertEqual([], comments.guide_errors('**' + ok + '**<br>' + ok))
        self.assertEqual([], comments.guide_errors('[' + ok + '](https://example.invalid/path)'))
        self.assertEqual([], comments.guide_errors('| ' + ok + ' | ' + ok + ' |'))
        self.assertEqual([], comments.guide_errors('~~~bash\n' + long + '\n~~~'))
        self.assertEqual([], comments.guide_errors('<span>' + ok + '</span>'))
        self.assertEqual([], comments.guide_errors('[`' + ok + '`](https://example.invalid/path)'))
        self.assertEqual([], comments.guide_errors('https://example.invalid/' + long))
        self.assertTrue(comments.guide_errors('`' + ok + '<br>`'))
        self.assertTrue(comments.prose_errors('x = 1  # ' + long, '.py'))
        self.assertTrue(comments.prose_errors('echo ok  # ' + long, '.sh'))
        self.assertFalse(comments.prose_errors("echo ' # " + long + "'", '.sh'))
        self.assertFalse(comments.prose_errors('# https://example.invalid/' + long, '.py'))
        self.assertTrue(comments.prose_errors('a: 1  # ' + long, '.yml'))
        self.assertTrue(comments.prose_errors('int a = 1; // ' + long, '.java'))
        self.assertFalse(comments.prose_errors("a: 'value # " + long + "'", '.yml'))
        for row in (long, '**' + long + '**', '| 例 | ' + long + ' |', '短い<br>' + long, chr(96) + long + chr(96)):
            self.assertTrue(comments.guide_errors(row))
        for suffix, prefix in (('.py', '# '), ('.sh', '# '), ('.yml', '# '), ('.js', '// '), ('.java', '// ')):
            self.assertFalse(comments.prose_errors(prefix + ok, suffix))
            self.assertTrue(comments.prose_errors(prefix + long, suffix))
        self.assertTrue(comments.prose_errors('# 一。' + '\n# 二。\n# 三。', '.py'))
        self.assertFalse(comments.prose_errors('# 一。\n# 二。\n# @param value : 値\n# @return なし', '.py'))
        for bad in ('ユーザ', 'サーバ', 'ディレクトリ', '更新します。', '更新する'):
            self.assertTrue(comments.prose_errors('# ' + bad, '.py'))
        self.assertFalse(comments.prose_errors('a: |\n  # ' + long, '.yml'))
        self.assertFalse(comments.prose_errors("cat <<'END'\n# " + long + '\nEND', '.sh'))
        self.assertFalse(comments.prose_errors('text = """\n# ' + long + '\n"""', '.py'))

    ##################################################################################################################################################
    # test_manual_paragraphsメソッド
    # 説明の開始行と長さを報告し、手順、参照、表、例の本文を除く。
    ##################################################################################################################################################
    def test_manual_paragraphs(self):
        import re
        versions = re.compile(r'(?!)')
        for separator in ('', '# 題', '| 表 |', '- 項目', '1. 操作', '  続き', '<a id="a"></a>', '![図](a)', '~~~\na\nb\nc\n~~~'):
            self.assertEqual([], comments.manual_errors('一\n二\n' + separator + '\n三\n四', versions), separator)
        self.assertEqual([(1, '説明が3行連続')], comments.manual_errors('一\n二\n三\n- 項目', versions))
        self.assertEqual([(2, '説明が4行連続')], comments.manual_errors('# 題\n一<br>\n二\n三\n四', versions))

    ##################################################################################################################################################
    # test_manual_versionsメソッド
    # 台帳の採用版はコード例でも拒否し、OS・規格と短い数値を許可する。
    ##################################################################################################################################################
    def test_manual_versions(self):
        lock = {
            'versions': {'tool': 'v8.12.3', 'chart': '2.0'}, 'kubernetes': {'version_minor': '1.35'},
            'runtime_binaries': {}, 'minecraft': {'game': {'version': '27.4', 'build': 517}},
            'extra': {'collection': '6.9.1', 'os': '26.04', 'protocol': '3.1.1'}
        }
        pattern = comments.version_pattern(lock)
        for text in ('例はv8.12.3', '| 1.35 |', '- 27.4', '1. build517', 'game b517', 'ビルド517', '```sh\ninstall 6.9.1\n```'):
            self.assertTrue(comments.manual_errors(text, pattern), text)
        self.assertFalse(comments.manual_errors('Ubuntu 26.04、SMB 3.1.1、2.0、1、18.12.3、8.12.30', pattern))

    ##################################################################################################################################################
    # test_width_exitメソッド
    # 手順書とコメントが上限を超えた場合に検査が失敗することを確認する。
    ##################################################################################################################################################
    def test_width_exit(self):
        import contextlib
        import io
        from pathlib import Path
        from tempfile import TemporaryDirectory
        from unittest.mock import patch

        with TemporaryDirectory() as tmp:
            root = Path(tmp) / 'Linux'
            (root / 'docs').mkdir(parents=True)
            for name in ('platforms/settings/versions.lock.json', 'platforms/setup/tools/confirmation-test.md'):
                (root / name).parent.mkdir(parents=True)
                (root / name).write_bytes((comments.ROOT / name).read_bytes())
            for path in comments.GUIDES:
                (root / path).write_text('あ' * 60, encoding='utf-8')
            path = root / 'example.py'
            path.write_text('# ' + 'あ' * 60, encoding='utf-8')
            with patch.object(comments, 'ROOT', root), contextlib.redirect_stdout(io.StringIO()):
                self.assertEqual(0, comments.main())
                for target in [path] + [root / name for name in comments.GUIDES]:
                    saved = target.read_text(encoding='utf-8')
                    target.write_text(saved + 'い', encoding='utf-8')
                    self.assertEqual(1, comments.main(), target.name)
                    target.write_text(saved, encoding='utf-8')

    ##################################################################################################################################################
    # test_rule_sectionメソッド
    # 手順書の規則と検査の上限、PRの起動コマンドを照合する。
    ##################################################################################################################################################
    def test_rule_section(self):
        root = comments.ROOT
        text = (root / 'README.md').read_text(encoding='utf-8')
        title = '## 資材のコメントのルール'
        self.assertEqual(1, text.splitlines().count(title))
        part = title + text.split(title, 1)[1].split('\n## ', 1)[0].rstrip()
        self.assertEqual(60, comments.LIMIT)
        for word in ('1行60字', '手順書', '2行', '台帳', '150桁', 'ユーザー', 'フォルダ', 'サーバー', '〜する。', '引数', '戻り値', 'ヘッダー', '秘密', '個人情報', 'Python', 'シェル', 'YAML', 'JavaScript', 'Java', 'HTML', 'CSS', 'PowerShell', 'PR'):
            self.assertIn(word, part)
        command = 'python3 platforms/setup/validate/validate_comments.py'
        self.assertIn(command, part)
        self.assertIn(command, (root / '.github/workflows/validate.yml').read_text(encoding='utf-8'))
        self.assertEqual(2, (root / 'docs/operations.md').read_text(encoding='utf-8').count('../README.md#資材のコメントのルール'))
        for guide in comments.GUIDES:
            self.assertFalse(comments.guide_errors((root / guide).read_text(encoding='utf-8')), guide)

if __name__ == '__main__':
    unittest.main()
