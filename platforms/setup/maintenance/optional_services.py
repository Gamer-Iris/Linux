######################################################################################################################################################
# ファイル   : optional_services.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Filter optional resources in an initial deployment; defaults preserve existing installations."""
import json
from pathlib import Path

import yaml
from core.manifest_paths import is_manifest_path


######################################################################################################################################################
# enabled 関数
# 任意機能の指定を読み、未指定は既存構成を保つ有効扱いにする。
# @param  settings           : featuresを持つ設定
# @return 値                  : Cloudflare・Discord・SMBそれぞれの有効状態
######################################################################################################################################################
def enabled(settings):
    return {k:bool(settings.get('features',{}).get(k,True)) for k in ('cloudflare','discord','smb')}


######################################################################################################################################################
# services 関数
# 音楽共有を使わない環境ではNavidromeを運用対象から外す。
######################################################################################################################################################
def services(settings, names):
    music = enabled(settings)['smb']
    return tuple(name for name in names if name != 'navidrome' or music)


######################################################################################################################################################
# filter_documents 関数
# 無効な機能に属するKubernetes資源を除き、それ以外の辞書はそのまま残す。
# @param  documents          : YAML文書一覧
# @param  flags              : 任意機能の有効状態
# @return 値                  : 残す資源の一覧。SMB無効時はNavidrome関連も除く
######################################################################################################################################################
def filter_documents(documents,flags):
    result=[]
    for doc in documents:
        if not isinstance(doc,dict):continue
        meta=doc.get('metadata',{});name=meta.get('name','');ns=meta.get('namespace','')
        if not flags['cloudflare'] and (ns=='cloudflare' or name in ('cloudflare','cloudflare-secret')):continue
        if not flags['smb'] and (ns=='navidrome' or name in ('navidrome','csi-driver-smb','navidrome-music-pv','navidrome-music-pvc','navidrome-smb-secret')):continue
        if not flags['discord'] and name=='alertmanager-discord-secret':continue
        if not flags['discord'] and doc.get('kind')=='AlertmanagerConfig' and 'discord' in json.dumps(doc).lower():continue
        result.append(doc)
    return result


######################################################################################################################################################
# apply 関数
# 任意機能が無効な場合にだけmanifestを選別し、Discord無効時は監視通知の参照も外す。
# @param  root               : 資材のルート
# @param  settings           : 任意機能設定
# @return なし
# @note   変更があるYAMLだけを書き出す。
######################################################################################################################################################
def apply(root,settings):
    flags=enabled(settings)
    if all(flags.values()):return
    for p in (root/'platforms/kubernetes').rglob('*.yml'):
        if not is_manifest_path(p, root / 'platforms/kubernetes/apps'):
            continue
        if p.name=='values.yml':
            if p.parent.name=='monitoring' and not flags['discord']:
                doc=yaml.safe_load(p.read_text(encoding='utf-8'))
                am=doc.setdefault('alertmanager',{})
                am['config']={'route':{'receiver':'null'},'receivers':[{'name':'null'}]}
                spec=am.setdefault('alertmanagerSpec',{});spec.pop('secrets',None)
                # チャートの設定に加えてSecretを使う独自設定も取り除く。
                for key in ('configSecret','useExistingSecret'):spec.pop(key,None)
                p.write_text(yaml.safe_dump(doc,sort_keys=False),encoding='utf-8',newline='\n')
            continue
        docs=list(yaml.safe_load_all(p.read_text(encoding='utf-8')))
        filtered=filter_documents(docs,flags)
        if filtered!=[x for x in docs if x is not None]:
            p.write_text(yaml.safe_dump_all(filtered,sort_keys=False) if filtered else '# Disabled by features in settings.\n',encoding='utf-8',newline='\n')
