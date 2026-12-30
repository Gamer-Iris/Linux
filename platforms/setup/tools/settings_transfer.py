######################################################################################################################################################
# ファイル   : settings_transfer.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

from pathlib import Path
import sys
import argparse
import json
import os

# 直接実行でもsetupの共通部品を読み込めるよう、基点をそろえる。
sys.path.insert(0, str(next(parent for parent in Path(__file__).resolve().parents if (parent / 'setup.sh').is_file() and (parent / 'site.yml').is_file())))

import yaml
from security.ssh_client import select_ssh; from security.ssh_client import private_file
from security.ssh_keys import SetupError; from security.ssh_keys import load_hosts
from tools.collect_keys import ssh, private_directory, key_state
from core.transient_settings import FIELDS; from core.transient_settings import remove
from core.automation_runtime import private_write
from security.credentials import leaves






FAILURE_MESSAGES = ('設定転送のSSH接続に失敗しました。接続先・認証・known_hostsを確認してください', '設定転送先の処理が拒否または失敗しました。サーバー側の設定と状態を確認してください')


######################################################################################################################################################
# reconcile 関数
# 現在の運用設定を使い、サーバーで回収済みの認証だけPCの控えから補う。
######################################################################################################################################################
def reconcile(current, archive):
    old = leaves(yaml.safe_load(archive))
    new = leaves(yaml.safe_load(current))
    fields = {key for key in FIELDS if new.get(key) == ''}
    if any(not isinstance(old.get(key), str) for key in fields):
        raise SetupError('PCの控えに必要な構築用認証の項目がありません')
    return remove(current, fields, {key: old[key] for key in fields})


######################################################################################################################################################
# main 関数
# 回収済み鍵で管理VMへ接続し、認証の復帰またはPC控えとの統合を行う。
######################################################################################################################################################
def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('restore', 'reconcile'))
    parser.add_argument('--archive', type=Path, required=True)
    parser.add_argument('--keys', type=Path, required=True)
    parser.add_argument('--output', type=Path)
    args = parser.parse_args()
    if args.archive.is_symlink() or not args.archive.is_file():
        raise SetupError('PCの保護した設定の控えが必要です')
    if os.name != 'nt' and args.archive.stat().st_mode & 0o077:
        raise SetupError('設定の控えを所有者限定にしてください')
    private_file(args.archive)
    raw = args.archive.read_bytes()
    settings = yaml.safe_load(raw)
    host = load_hosts(settings, ['control_plane'])[0]
    if host['name'] != 'ubuntu-101':
        raise SetupError('管理VMだけを対象にしてください')
    key = args.keys / 'ubuntu-101/id_ed25519'
    state = key_state(args.keys)
    if (state / 'pending.json').exists():
        raise SetupError('鍵の回収が完了していません')
    known = state / 'known_hosts'
    if key.is_symlink() or known.is_symlink() or not key.is_file() or not known.is_file():
        raise SetupError('回収済みの管理VMの鍵とknown_hostsが必要です')
    private_file(key)
    private_file(known)
    options = ['-i', str(key), '-o', 'StrictHostKeyChecking=yes', '-o', 'BatchMode=yes']
    binary = select_ssh()
    if args.action == 'restore':
        values = leaves(settings)
        payload = json.dumps({name: values[name] for name in sorted(FIELDS)})
        ssh(binary, host, known, payload, options, command='python3 "$HOME/Linux/platforms/setup/security/settings_lifecycle.py" restore-settings', failure_messages=FAILURE_MESSAGES)
    else:
        if args.output is None or args.output.exists() or args.output.is_symlink():
            raise SetupError('統合結果には新しい出力ファイルを指定してください')
        if args.output.parent.exists() or args.output.parent.is_symlink():
            raise SetupError('統合結果には新しい専用フォルダを指定してください')
        current = ssh(binary, host, known, '', options, command='cat "$HOME/Linux/platforms/settings/settings_secret.yml"', failure_messages=FAILURE_MESSAGES)
        combined = reconcile(current, raw)
        private_directory(args.output.parent)
        try:
            private_write(args.output, combined)
        except OSError:
            # 今回作った空の保存先だけを戻し、同じコマンドで保存をやり直せるようにする。
            if not args.output.exists() and not args.output.is_symlink():
                args.output.parent.rmdir()
            raise
        private_file(args.output)
    print('設定の処理が完了しました。値は表示しません')


######################################################################################################################################################
# entrypoint 関数
# 固定の拒否理由を表示し、外部例外の本文や接続先は表示しない。
######################################################################################################################################################
def entrypoint():
    try:
        main()
    except SetupError as error:
        raise SystemExit(str(error))
    except Exception as error:
        raise SystemExit('設定転送を停止しました。例外の種類: ' + type(error).__name__)


if __name__ == '__main__':
    entrypoint()
