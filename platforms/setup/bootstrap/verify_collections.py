######################################################################################################################################################
# ファイル   : verify_collections.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Verify required collections bundled with the selected Ansible distribution."""
import argparse
import importlib.metadata
import json
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[3]


######################################################################################################################################################
# verify 関数
# 固定Ansibleに同梱されるcollectionの存在と版を検査する。
# @param  -
# @return Path               : ansible_collectionsを含む親フォルダ
# @error distributionの不足・版違い・別collectionの混入はSystemExitで停止する。
######################################################################################################################################################
def verify():
    here=Path(__file__).resolve().parents[1]
    required=yaml.safe_load((ROOT / 'platforms/setup/requirements.yml').read_text(encoding='utf-8'))['collections']
    expected=json.loads((ROOT / 'platforms/settings/versions.lock.json').read_text(encoding='utf-8'))['versions']['ansible']
    try:
        distribution=importlib.metadata.distribution('ansible')
    except importlib.metadata.PackageNotFoundError:
        raise SystemExit('固定Ansible distributionがありません') from None
    if distribution.version!=expected:
        raise SystemExit('Ansible distributionの版が固定資材と一致しません')
    base=Path(distribution.locate_file('ansible_collections')).resolve()
    if any((parent/'collections/ansible_collections').exists() for parent in (here,here.parents[1])):
        raise SystemExit('playbook側に別のcollectionがあります。同梱だけを使用してください')
    for item in required:
        manifest=base.joinpath(*item['name'].split('.'))/'MANIFEST.json'
        if not manifest.is_file() or json.loads(manifest.read_text(encoding='utf-8'))['collection_info']['version']!=item['version']:
            raise SystemExit('同梱collectionの版が固定資材と一致しません')
    return base.parent

if __name__=='__main__':
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--path',action='store_true')
    args=parser.parse_args()
    root=verify()
    if args.path:print(root)
