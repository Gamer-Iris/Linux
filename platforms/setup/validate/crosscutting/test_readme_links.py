######################################################################################################################################################
# ファイル   : test_readme_links.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import re
from pathlib import Path
import tempfile
import unittest


######################################################################################################################################################
# diagram_link 関数
# READMEのネットワーク図がリポジトリ内の実在ファイルを指すことを確かめる。
######################################################################################################################################################
def diagram_link(root):
    text = (root / 'README.md').read_text(encoding='utf-8')
    match = re.search(r'## ネットワーク図\n\n<img src="([^"]+)"', text)
    if not match:
        raise ValueError('network diagram link missing')
    target = (root / match.group(1)).resolve()
    if not target.is_relative_to(root.resolve()) or not target.is_file():
        raise ValueError('network diagram link broken')


######################################################################################################################################################
# ReadmeLinksTestsクラス
# 図の削除・誤ったリンク先・節の欠落を検出する。
######################################################################################################################################################
class ReadmeLinksTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_repository_diagramメソッド
    # 実際のREADMEから図を参照できることを確認する。
    ##################################################################################################################################################
    def test_repository_diagram(self):
        diagram_link(Path(__file__).resolve().parents[4])

    ##################################################################################################################################################
    # test_broken_link_mutationsメソッド
    # リンク先・見出し・画像をわざと壊した各場合に失敗させる。
    ##################################################################################################################################################
    def test_broken_link_mutations(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            image = root / 'diagram.svg'
            image.write_text('<svg/>', encoding='utf-8')
            valid = '## ネットワーク図\n\n<img src="diagram.svg">'
            (root / 'README.md').write_text(valid, encoding='utf-8')
            diagram_link(root)
            for content in (valid.replace('diagram.svg', 'missing.svg'), valid.replace('## ネットワーク図', '## 別の図')):
                (root / 'README.md').write_text(content, encoding='utf-8')
                with self.assertRaises(ValueError):
                    diagram_link(root)
            (root / 'README.md').write_text(valid, encoding='utf-8')
            image.unlink()
            with self.assertRaises(ValueError):
                diagram_link(root)


if __name__ == '__main__':
    unittest.main()
