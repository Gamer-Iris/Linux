######################################################################################################################################################
# ファイル   : version_lock.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Apply the reviewed release lock without querying upstream or exposing settings."""
import argparse
import json
from pathlib import Path
import re

import yaml

ROOT = Path(__file__).resolve().parents[3]


LOCK = (ROOT / 'platforms/settings/versions.lock.json')


######################################################################################################################################################
# read_lock 関数
# 固定版の記録を読み、空欄やlatestのような不定の版を拒否する。
# @param  -
# @return dict               : 固定版と対応範囲の記録
# @error 版の書式が不正ならValueError。
######################################################################################################################################################
def read_lock():
    lock = json.loads(LOCK.read_text(encoding='utf-8'))
    for value in lock['versions'].values():
        if not isinstance(value, str) or not re.fullmatch(r'v?\d+\.\d+\.\d+(?:[-~.\w]+)?', value):
            raise ValueError('Invalid reviewed release lock')
    return lock


######################################################################################################################################################
# compatible 関数
# 利用者の承認値に頼らず、設定がレビュー済みの組み合わせと一致するか調べる。
# @param  data               : Kubernetesとversionsを含む設定
# @return bool               : 対応範囲の確認済み印と全固定値が一致した場合だけTrue
######################################################################################################################################################
def compatible(data):
    lock = read_lock()
    review = lock.get('compatibility', {})
    return (
        review.get('status') == 'official-ranges-reviewed'
        and all(data.get('kubernetes', {}).get(k) == v for k, v in lock['kubernetes'].items())
        and all(data.get('versions', {}).get(k) == v for k, v in lock['versions'].items())
    )


######################################################################################################################################################
# apply 関数
# 設定の採用版をlockへ合わせ、必要な場合だけ元の版を退避する。
# @param  settings           : 書き換える秘密設定のPath
# @param  rollback           : 承認済みの旧版を書き出すPath
# @return bool               : 更新したらTrue、一致していたらFalse
# @note   設定側の互換性承認項目は除き、資材側のレビュー日時を記録する。
######################################################################################################################################################
def apply(settings, rollback):
    lock = read_lock()
    data = yaml.safe_load(settings.read_text(encoding='utf-8'))
    old = {'kubernetes': dict(data.get('kubernetes', {})), 'versions': dict(data.get('versions', {}))}
    changed = any(data.get('kubernetes', {}).get(k) != v for k,v in lock['kubernetes'].items())
    changed |= any(data.get('versions', {}).get(k) != v for k,v in lock['versions'].items())
    needs_timestamp = data.get('versions', {}).get('resolved_at') != lock['reviewed_at']
    if not changed and not needs_timestamp:
        return False
    if changed and data.get('versions', {}).get('compatibility_reviewed') is True:
        rollback.write_text(yaml.safe_dump(old,sort_keys=False),encoding='utf-8')
        rollback.chmod(0o600)
    data.setdefault('kubernetes', {}).update(lock['kubernetes'])
    data.setdefault('versions', {}).update(lock['versions'])
    data['versions'].pop('compatibility_reviewed', None)
    data['versions'].pop('compatibility_reviewed_at', None)
    data['versions']['resolved_at'] = lock['reviewed_at']
    settings.write_text(yaml.safe_dump(data,allow_unicode=True,sort_keys=False),encoding='utf-8')
    settings.chmod(0o600)
    return True


######################################################################################################################################################
# main 関数
# 固定版の単一項目を表示するか、設定へ一括適用するCLIを受け付ける。
# @param  -
# @return なし
# @note   getは版、applyは変更有無だけを表示する。
######################################################################################################################################################
def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('action',choices=['get','apply'])
    parser.add_argument('value')
    args=parser.parse_args()
    if args.action=='get':
        print(read_lock()['versions'][args.value])
    else:
        changed=apply(Path(args.value),(ROOT / 'platforms/settings/versions_rollback.yml'))
        print('Reviewed version lock applied.' if changed else 'Reviewed versions unchanged.')

if __name__=='__main__':
    main()
