######################################################################################################################################################
# ファイル   : test_headers.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""全資材のヘッダーが同じ書式であることを確認する。"""
from pathlib import Path
from datetime import date
import re
import subprocess
import unittest

ROOT=Path(__file__).resolve().parents[4]
STYLES={'.sql':'-- ','.gs':'//'}
TYPES={'.yml','.yaml','.sh','.py','.java','.sql','.gs','.j2','.cfg'}


######################################################################################################################################################
# header_errors 関数
# ヘッダーと共通書式の違いを返し、一致すれば空にする。
######################################################################################################################################################
def header_errors(name,text):
    prefix=STYLES.get(Path(name).suffix,'')
    lines=text.replace('\r\n','\n').lstrip('\ufeff').split('\n')
    bar=prefix+'#'*(150-len(prefix))
    blank=(prefix+'#') if prefix!='-- ' else '--'
    comment=(prefix+'# ') if prefix!='-- ' else '-- '
    dash=comment+'-'*(150-len(comment))
    bars=[i for i,line in enumerate(lines[:60]) if line==bar]
    if len(bars)<2:return ['先頭の区切り線']
    block=lines[bars[0]+1:bars[1]]
    errors=[]
    if not block or not re.fullmatch(re.escape(comment)+r'ファイル   : '+re.escape(Path(name).name),block[0]):errors.append('1行目のファイル名')
    if dash not in block:return errors+['中央の区切り線']
    middle=block.index(dash)
    if block[middle-1].rstrip()!=blank:errors.append('中央の区切り線の前の空行')
    if block[middle+1:middle+2]!=[comment+'【修正履歴】']:errors.append('修正履歴の見出し')
    if block[-1].rstrip()!=blank:errors.append('最後の空行')
    if any(re.search(r'(?:yamllint|shellcheck) (?:disable|enable)',line) for line in block):errors.append('ヘッダー内の検査用コメント')
    if not all(re.match(re.escape(comment)+r'V-\d{3}      : \d{4}/\d{2}/\d{2} {17}\S',line) for line in block[middle+2:-1]):errors.append('修正履歴の行')
    previous = date(2027, 1, 9)
    initial = False
    for line in block[middle+2:-1]:
        match = re.match(re.escape(comment) + r'V-(\d{3})      : (\d{4})/(\d{2})/(\d{2}) ', line)
        if not match:
            continue
        initial |= match[1] == '001'
        try:
            current = date(*map(int, match.groups()[1:]))
        except ValueError:
            errors.append('存在しない日付')
            continue
        if current < previous:
            errors.append('初版の日付' if match[1] == '001' else '修正履歴の日付の逆転')
        previous = current
    if not initial:
        errors.append('初版の修正履歴')
    return errors


######################################################################################################################################################
# HeaderTestsクラス
# 資材全体で同じヘッダー書式を保っていることを確認する。
######################################################################################################################################################
class HeaderTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_every_file_uses_the_common_headerメソッド
    # 対象拡張子の全ファイルを列挙し、ヘッダーの欠落・不一致を検出する。
    ##################################################################################################################################################
    def test_every_file_uses_the_common_header(self):
        names=subprocess.run(['git','-C',str(ROOT),'-c','core.quotepath=off','ls-files','--cached','--others','--exclude-standard'],capture_output=True,check=True).stdout.decode('utf-8').splitlines()
        names=[name for name in names if Path(name).suffix in TYPES and (ROOT/name).is_file()]
        self.assertGreater(len(names),100)
        problems={name:errors for name in names if (errors:=header_errors(name,(ROOT/name).read_text(encoding='utf-8')))}
        self.assertEqual({},problems)

    ##################################################################################################################################################
    # test_initial_date_mutationメソッド
    # 古い日付・実在しない日付・履歴の逆転を拒否し、後の日付は認める。
    ##################################################################################################################################################
    def test_initial_date_mutation(self):
        text = Path(__file__).read_text(encoding='utf-8')
        self.assertEqual([], header_errors('test_headers.py', text))
        old_date = '2027/01/' + '03'
        self.assertIn('初版の日付', header_errors('test_headers.py', text.replace('2027/01/09', old_date)))
        self.assertEqual([], header_errors('test_headers.py', text.replace('2027/01/09', '2028/02/29')))
        self.assertIn('存在しない日付', header_errors('test_headers.py', text.replace('2027/01/09', '2027/02/29')))
        history = '# V-002      : 2028/01/01                 Gamer-Iris   更新\n'
        marker = '# V-001      : 2027/01/09                 Gamer-Iris   新規作成\n'
        extended = text.replace(marker, marker + history, 1)
        self.assertEqual([], header_errors('test_headers.py', extended))
        self.assertIn('修正履歴の日付の逆転', header_errors('test_headers.py', extended.replace('2028/01/01', old_date)))


if __name__=='__main__':unittest.main()
