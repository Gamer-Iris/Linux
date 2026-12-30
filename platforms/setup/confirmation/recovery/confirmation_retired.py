######################################################################################################################################################
# ファイル   : confirmation_retired.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""本人が確認した旧退避の削除記録と、実際の残存を別々に照合する。"""
import hashlib
import json
import uuid

from apps import kubectl
from core.automation_runtime import private_write
from backup.backup_store import mount_store; from backup.backup_store import unmount_store
from security.ssh_keys import SetupError
from confirmation.recovery.confirmation_operations import private_json
from confirmation.recovery.confirmation_cleanup import clean


######################################################################################################################################################
# verify 関数
# 削除は実行せず、現在の共有・クラスタと削除済みの実体を確認する。
######################################################################################################################################################
def verify(settings, state, source):
    current = (state / 'cluster-uid').read_text().strip()
    if str(uuid.UUID(source)) != source or source == current:
        raise SetupError('現在と異なる旧クラスタを指定してください')
    saved = private_json(state / ('retired-backup-' + source + '.json'))
    value = settings['backup']
    expected = hashlib.sha256(json.dumps([value['smb_server'], value['smb_share']], separators=(',', ':')).encode()).hexdigest()
    if saved.get('source_uid') != source or saved.get('current_uid') != current or saved.get('share_sha256') != expected or saved.get('approved') is not True or saved.get('completed') is not True:
        raise SetupError('本人の確認と削除完了の記録が一致しません')
    if str(uuid.UUID(saved['creation_id'])) != saved['creation_id'] or not isinstance(saved.get('files'), dict) or not saved['files']:
        raise SetupError('削除対象の作成記録がありません')
    try:
        folder = mount_store(settings, current, read_only=True)
        if folder.name != current or folder.parent.name != 'linux-production' or any(path.is_symlink() for path in (folder, *folder.parents)):
            raise SetupError('現在の保存先が違います')
        target = folder.parent / source
        return not target.exists() and not target.is_symlink()
    finally:
        unmount_store(settings)


######################################################################################################################################################
# residue 関数
# 旧退避と試験の所有記録を確認し、稼働側に孤立した試験資源がないか読む。
######################################################################################################################################################
def residue(settings, state, source):
    clean(state)
    if not verify(settings, state, source):
        return False
    for kind in ('namespaces', 'pods', 'pvc', 'pv', 'services', 'serviceaccounts', 'roles', 'rolebindings', 'jobs'):
        values = json.loads(kubectl('get', kind, '-A', '-o', 'json').stdout)['items']
        for value in values:
            meta = value['metadata']
            names = (meta.get('name', ''), meta.get('namespace', ''), value.get('spec', {}).get('claimRef', {}).get('namespace', ''))
            if meta.get('annotations', {}).get('confirmation-owner') or any(name.startswith(('test-confirmation-', 'linux-browser-', 'linux-restore-')) for name in names):
                return False
    private_write(state / 'confirmation-retention.json', json.dumps({'remaining': ['Discordの試験通知', 'アプリのアクセス・再生履歴', '提供者の監査履歴', '新規登録までの注釈変更履歴', '最終の確認結果'], 'credentials': '専用キーは設定した期限で無効になる。期限までの残存を許容する。'}, ensure_ascii=False))
    return True
