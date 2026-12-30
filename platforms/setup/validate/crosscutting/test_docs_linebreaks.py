######################################################################################################################################################
# ファイル   : test_docs_linebreaks.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""README・手順書の文が、GitHubの表示でも1文ごとに改行されることを確認する。"""
from pathlib import Path
import json
import re
import unittest

ROOT = Path(__file__).resolve().parents[4]
FENCE = re.compile(r"\s*(?:>\s*)?(```|~~~)")
BLOCK = re.compile(r"\s*(?:$|#|\||<(?!br)|-{3,}\s*$|(?:[-*+]|\d+\.)\s|>\s*$)")


######################################################################################################################################################
# sentence_ends 関数
# コード、リンク、括弧の外にある句点の直後の位置を返す。
######################################################################################################################################################
def sentence_ends(text):
    ends, depth, code = [], 0, False
    for index, char in enumerate(text):
        if char == "`":
            code = not code
        elif code:
            continue
        elif char in "（「『([【":
            depth += 1
        elif char in "）」』)]】":
            depth = max(0, depth - 1)
        elif char == "。" and depth == 0:
            ends.append(index + 1)
    return ends


######################################################################################################################################################
# missing_breaks 関数
# GitHubの表示で文が同じ行につながる行番号を返す。
######################################################################################################################################################
def missing_breaks(text):
    lines, problems, fenced = text.split("\n"), [], False
    for number, line in enumerate(lines, 1):
        if FENCE.match(line):
            fenced = not fenced
            continue
        if fenced or re.match(r"\s*(?:#|<(?!br))", line):
            continue
        rests = [line[end:].strip().lstrip("*") for end in sentence_ends(line)]
        if any(rest and not rest.startswith(("<", "|")) for rest in rests):
            problems.append(number)
        following = lines[number] if number < len(lines) else ""
        prose = line.strip() and not line.lstrip().startswith("|") and not re.fullmatch(r"\s*(?:-{3,}|>)\s*", line)
        joined = prose and not BLOCK.match(following) and not FENCE.match(following)
        if joined and not line.rstrip().endswith(("<br>", ">")):
            problems.append(number)
    return problems


######################################################################################################################################################
# DocsLineBreakTestsクラス
# READMEと手順書の本文が一文ごとに改行されることを確認する。
######################################################################################################################################################
class DocsLineBreakTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_documented_countsメソッド
    # 手順書の件数を表とゲーム用の固定版から数え直す。
    ##################################################################################################################################################
    def test_documented_counts(self):
        setup = ROOT / 'platforms/setup'
        game = setup / 'confirmation/game'
        guide = (setup / 'tools/confirmation-test.md').read_text(encoding='utf-8')
        packages = json.loads((game / 'clients/package-lock.json').read_bytes())['packages']
        urls = [entry['resolved'] for name, entry in packages.items() if name]
        jars = json.loads((game / 'confirmation-game-lock.json').read_bytes())['java']['dependencies']
        self.assertRegex(guide, rf'(?m)^.*jar.*(?<!\d){len(jars)}個')
        self.assertRegex(guide, rf'(?m)^.*依存.*(?<!\d){len(urls)}件.*URL.*(?<!\d){len(set(urls))}件')
        operations = (ROOT / 'docs/operations.md').read_text(encoding='utf-8')
        section = operations.split('### コマンドで行う', 1)[1].split('### ', 1)[0]
        count = sum(line.startswith('|') for line in section.splitlines()) - 2
        self.assertRegex(section, rf'(?<!\d){count}(?:つ|組|例|件|グループ)')
        for text in (guide, operations):
            self.assertRegex(text, r'(?m)^.*ubuntu-101.*linux-confirmation\.service.*95分')

    ##################################################################################################################################################
    # test_every_sentence_starts_on_its_own_lineメソッド
    # 対象のMarkdown全てに不足した改行がないことを確かめる。
    ##################################################################################################################################################
    def test_every_sentence_starts_on_its_own_line(self):
        for path in ((Path(__file__).resolve().parents[4] / 'README.md'), *sorted((ROOT / "docs").glob("*.md")), (Path(__file__).resolve().parents[4] / 'platforms/setup/tools/confirmation-test.md')):
            with self.subTest(path=path.name):
                text = path.read_text(encoding="utf-8")
                self.assertEqual([], missing_breaks(text))
                self.assertNotRegex(text, r'(?m)^(?![ \t]*\|).*<br>[ \t]*\n(?:[ \t]*\n|\Z)')


if __name__ == "__main__":
    unittest.main()
