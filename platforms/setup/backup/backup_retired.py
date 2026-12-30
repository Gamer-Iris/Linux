######################################################################################################################################################
# ファイル   : backup_retired.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import json
from pathlib import Path
import re
import uuid

from apps import SETTINGS
from core.automation_runtime import private_write
from backup.backup_cleanup import confirm
from backup.backup_store import checksum; from backup.backup_store import mount_store
from security.ssh_keys import SetupError


######################################################################################################################################################
# listed_files 関数
# リンクと特殊ファイルを拒否し、専用フォルダ内だけの内容を照合する。
######################################################################################################################################################
def listed_files(folder):
    result = {}
    pending = [folder]
    while pending:
        path = pending.pop()
        if path.is_symlink():
            raise SetupError('旧バックアップにリンクがあります')
        name = path.relative_to(folder).as_posix()
        if path.is_dir():
            result[name] = {'kind': 'directory'}
            pending.extend(path.iterdir())
        elif path.is_file():
            result[name] = {'kind': 'file', 'sha256': checksum(path), 'bytes': path.stat().st_size}
        else:
            raise SetupError('旧バックアップに不明なファイルがあります')
    return result


######################################################################################################################################################
# validate_creation 関数
# 別クラスタの所有印と作成一覧を照合し、一覧外のファイルを消さない。
######################################################################################################################################################
def validate_creation(folder, source_uid, current_uid):
    if not re.fullmatch(r'[a-f0-9-]{36}', source_uid or '') or str(uuid.UUID(source_uid)) != source_uid or source_uid == current_uid:
        raise SetupError('削除できるのは現在と異なる旧クラスタUIDだけです')
    if folder.name != source_uid or folder.parent.name != 'linux-production' or any(p.is_symlink() for p in (folder, *folder.parents)):
        raise SetupError('旧クラスタの専用保存先を確認できません')
    owner = json.loads((folder / 'owner.json').read_text())
    creation = json.loads((folder / 'created.json').read_text())
    expected = dict(purpose='linux-production-backup', cluster_uid=source_uid)
    if owner != expected or any(creation.get(key) != value for key, value in expected.items()):
        raise SetupError('旧クラスタの所有印と作成記録が違います')
    if str(uuid.UUID(creation['creation_id'])) != creation['creation_id']:
        raise SetupError('旧クラスタの作成識別子が不正です')
    allowed = set(creation['paths']) | {'.'}
    for name in allowed:
        if name != '.' and (not name or '\\' in name or Path(name).is_absolute() or '..' in Path(name).parts or Path(name).as_posix() != name):
            raise SetupError('作成記録に範囲外のパスがあります')
    if any(item.name.startswith('degraded-') for item in folder.iterdir()):
        raise SetupError('縮退世代を含む保存先は一括削除できません')
    files = listed_files(folder)
    if set(files) - allowed:
        raise SetupError('作成記録にないファイルがあります。削除しません')
    return creation['creation_id'], files


######################################################################################################################################################
# remove_listed 関数
# 確認済みの内容だけを末端から削除し、中断後は残存分を再照合する。
######################################################################################################################################################
def remove_listed(folder, records):
    if any(path.is_symlink() for path in (folder, *folder.parents)):
        raise SetupError('削除先がリンクへ変わっています')
    if not folder.exists():
        return
    found = listed_files(folder)
    if any(records.get(name) != item for name, item in found.items()):
        raise SetupError('確認後に旧バックアップが変わっています')
    ordered = sorted(found, key=lambda name: (name not in ('owner.json', 'created.json', '.'), len(Path(name).parts), name), reverse=True)
    for name in ordered:
        path = folder if name == '.' else folder / name
        item = found[name]
        if any(parent.is_symlink() for parent in (path, *path.parents)):
            raise SetupError('削除直前にパスがリンクへ変わっています')
        if item['kind'] == 'directory':
            path.rmdir()
        else:
            if path.is_symlink() or checksum(path) != item['sha256']:
                raise SetupError('削除直前にファイルが変わっています')
            path.unlink()


######################################################################################################################################################
# cleanup 関数
# 新環境の復元確認後、承認された旧クラスタの専用フォルダを削除する。
######################################################################################################################################################
def cleanup(settings, state, source_uid):
    current = (state / 'cluster-uid').read_text().strip()
    if not re.fullmatch(r'[a-f0-9-]{36}', source_uid or '') or source_uid == current:
        raise SetupError('旧クラスタUIDを指定してください。現在のクラスタは削除できません')
    evidence = json.loads((state / 'restore-verified.json').read_text())
    if evidence.get('settings_sha256') != checksum(SETTINGS):
        raise SetupError('現在の設定で復元検査を完了してください')
    from backup.backup_operations import open_store
    catalogue = json.loads(open_store(settings, state).read(evidence['run'], 'catalogue'))
    if catalogue.get('cluster_uid') != current or not catalogue.get('full') or not catalogue.get('backup_complete') or catalogue.get('settings_sha256') != evidence['settings_sha256']:
        raise SetupError('作り直した環境の全バックアップを確認できません')
    from backup.backup_store import MOUNT
    folder = MOUNT / 'linux-production' / source_uid
    journal = state / ('retired-backup-' + source_uid + '.json')
    if journal.is_symlink():
        raise SetupError('旧バックアップ削除記録がリンクです')
    if journal.exists():
        saved = json.loads(journal.read_text())
        if saved['source_uid'] != source_uid or saved['current_uid'] != current or saved['share_sha256'] != share_identity(settings):
            raise SetupError('旧バックアップ削除の対象が変わっています')
        if not folder.exists():
            if saved.get('completed') or saved.get('approved'):
                saved['completed'] = True
                private_write(journal, json.dumps(saved))
                return
        if not saved.get('approved'):
            raise SetupError('旧バックアップ削除の承認記録がありません')
    else:
        folder = mount_store(settings, source_uid, read_only=True)
        creation, files = validate_creation(folder, source_uid, current)
        for name, item in sorted(files.items()):
            print(name + (' ' + str(item['bytes']) + ' bytes' if item['kind'] == 'file' else '/'))
        confirm('旧クラスタ ' + source_uid + ' の専用フォルダと上の全ファイルを削除します。復号鍵も失います。', 'DELETE OLD ' + source_uid)
        saved = dict(source_uid=source_uid, current_uid=current, creation_id=creation, share_sha256=share_identity(settings), files=files, approved=True, completed=False)
        private_write(journal, json.dumps(saved))
    remove_listed(folder, saved['files'])
    saved['completed'] = True
    private_write(journal, json.dumps(saved))


######################################################################################################################################################
# share_identity 関数
# 再開時に別の共有へ削除対象が移らないよう、接続先の識別情報だけを照合する。
######################################################################################################################################################
def share_identity(settings):
    import hashlib
    value = settings['backup']
    return hashlib.sha256(json.dumps([value['smb_server'], value['smb_share']], separators=(',', ':')).encode()).hexdigest()
