######################################################################################################################################################
# ファイル   : operation_receipts.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""通常処理の成否と分離し、実行ごとの確認試験用記録を残す。"""
from pathlib import Path
import sys
import argparse
import base64
from datetime import datetime, timezone
import hashlib
import json
import re
import subprocess
import uuid

# 直接実行でもsetupの共通部品を読み込めるよう、基点をそろえる。
sys.path.insert(0, str(next(parent for parent in Path(__file__).resolve().parents if (parent / 'setup.sh').is_file() and (parent / 'site.yml').is_file())))

from core.automation_runtime import private_write
from security.ssh_keys import SetupError






HOSTS = tuple(sorted(['pve-0' + str(i) for i in range(1, 7)] + ['ubuntu-101', 'ubuntu-201', 'ubuntu-301']))
CHECKS = dict(zip(('check_prerequisites', 'check_not_root', 'check_settings', 'check_git_checkout', 'check_roles', 'check_inventory', 'check_ssh', 'check_appnotice', 'check_github_api_permissions', 'check_build_dependency_connectivity', 'check_argocd_key', 'check_rook_env', 'check_ansible_ping', 'check_supported_k8s_platforms', 'check_k8s_firewall'), ('必要な道具', '作業ユーザー', '設定項目', '取得済みの資材', '構築用の処理', '機器の一覧', 'SSHの接続', '通知の準備', '登録先の権限', '配布元への接続', '配備用の鍵', '保存領域の準備', '管理命令の到達', '対応するOSと構成', 'クラスタの通信条件')))


######################################################################################################################################################
# warning 関数
# 記録だけの失敗を、秘密や例外本文を含めずに知らせる。
######################################################################################################################################################
def warning():
    print('確認試験用記録を保存できませんでした。通常処理の成否とは別です。今回の記録は未確認として扱ってください。', file=sys.stderr)


######################################################################################################################################################
# start 関数
# 新しい実行IDで未完了記録を作り、以前の記録を今回の結果として使わせない。
######################################################################################################################################################
def start(folder, kind):
    try:
        if kind not in ('keys', 'precheck', 'teardown') or folder.is_symlink():
            raise ValueError()
        folder.mkdir(parents=True, mode=0o700, exist_ok=True)
        run = 'test-' + uuid.uuid4().hex
        commit = subprocess.run(
            ['git', '-C', str(Path(__file__).resolve().parents[3]), 'rev-parse', 'HEAD'],
            capture_output=True, check=True, timeout=15
        ).stdout.decode().strip()
        if not re.fullmatch('[a-f0-9]{40}', commit):
            raise ValueError()
        value = dict(schema=1, kind=kind, run=run, commit=commit, started_at=datetime.now(timezone.utc).isoformat(), complete=False, hosts=list(HOSTS))
        path = folder / (run + '.json')
        private_write(path, json.dumps(value))
        print('確認試験用記録: ' + str(path), file=sys.stderr)
        return path
    except Exception:
        warning()
        return None


######################################################################################################################################################
# public_fingerprints 関数
# 公開鍵だけからOpenSSH形式のSHA256指紋を作り、台数と鍵種を照合する。
######################################################################################################################################################
def public_fingerprints(keys):
    result = {}
    for name in HOSTS:
        path = keys / name / 'id_ed25519.pub'
        if path.is_symlink():
            raise SetupError('公開鍵の控えにリンクがあります')
        fields = path.read_text(encoding='utf-8').split()
        if len(fields) < 2 or fields[0] != 'ssh-ed25519':
            raise SetupError('公開鍵の形式が違います')
        raw = base64.b64decode(fields[1], validate=True)
        if len(raw) != 51 or raw[:19] != b'\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20':
            raise SetupError('公開鍵の形式が違います')
        result[name] = 'SHA256:' + base64.b64encode(hashlib.sha256(raw).digest()).decode().rstrip('=')
    if len(set(result.values())) != len(HOSTS):
        raise SetupError('公開鍵が重複しています')
    return result


######################################################################################################################################################
# finish 関数
# 許可した項目と成功条件だけを完了記録にし、書込み失敗は別の警告にする。
######################################################################################################################################################
def finish(path, **fields):
    try:
        if path is None or path.is_symlink():
            raise ValueError()
        value = json.loads(path.read_text(encoding='utf-8'))
        base = {'schema', 'kind', 'run', 'commit', 'started_at', 'complete', 'hosts'}
        if set(value) - base - {'checks'} or not base <= set(value) or value['schema'] != 1 or value['complete'] is not False:
            raise ValueError()
        kind = value['kind']
        if kind not in ('precheck', 'keys', 'teardown') or value['hosts'] != list(HOSTS) or path.stem != value['run'] or not re.fullmatch('test-[a-f0-9]{32}', value['run']) or not re.fullmatch('[a-f0-9]{40}', value['commit']):
            raise ValueError()
        started = datetime.fromisoformat(value['started_at'])
        if started.tzinfo is None or started > datetime.now(timezone.utc):
            raise ValueError()
        expected = {'checks'} if kind == 'precheck' else {'fingerprints', 'copies_verified', 'connections_verified', 'server_private_absent'} if kind == 'keys' else {'cluster_uid', 'machine_ids', 'fingerprints', 'steps_total', 'steps_completed'}
        if set(fields) != expected:
            raise ValueError()
        if kind == 'precheck':
            if fields['checks'] != [dict(id=name, prerequisite=label, status='OK') for name, label in CHECKS.items()]:
                raise ValueError()
        else:
            fingerprints = fields['fingerprints']
            if set(fingerprints) != set(HOSTS) or len(set(fingerprints.values())) != 9 or not all(re.fullmatch(r'SHA256:[A-Za-z0-9+/]{43}', item) for item in fingerprints.values()):
                raise ValueError()
        if kind == 'keys' and (type(fields['copies_verified']) is not int or fields['copies_verified'] != 1 or fields['connections_verified'] != dict.fromkeys(HOSTS, True) or fields['server_private_absent'] is not True):
            raise ValueError()
        if kind == 'teardown':
            machines = fields['machine_ids']
            if set(machines) != set(HOSTS[:6]) or len(set(machines.values())) != 6 or not all(re.fullmatch('[a-f0-9]{64}', item) for item in machines.values()):
                raise ValueError()
            if not re.fullmatch('[a-f0-9-]{36}', fields['cluster_uid']) or type(fields['steps_total']) is not int or fields['steps_total'] <= 0 or fields['steps_total'] != fields['steps_completed']:
                raise ValueError()
        value.update(fields, completed_at=datetime.now(timezone.utc).isoformat(), complete=True)
        private_write(path, json.dumps(value, ensure_ascii=False))
        return True
    except Exception:
        warning()
        return False


######################################################################################################################################################
# main 関数
# shellの成功した検査だけを順番に記録し、欠けた検査があれば完了させない。
######################################################################################################################################################
def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('start', 'check', 'finish'))
    parser.add_argument('path', type=Path)
    parser.add_argument('check', nargs='?')
    args = parser.parse_args()
    try:
        if args.action == 'start':
            path = start(args.path, 'precheck')
            if path:
                print(path)
        elif args.action == 'check':
            value = json.loads(args.path.read_text(encoding='utf-8'))
            if args.path.is_symlink() or value['complete'] is not False or args.check not in CHECKS:
                raise ValueError()
            value.setdefault('checks', []).append(dict(id=args.check, prerequisite=CHECKS[args.check], status='OK'))
            private_write(args.path, json.dumps(value, ensure_ascii=False))
        else:
            value = json.loads(args.path.read_text(encoding='utf-8'))
            finish(args.path, checks=value.get('checks', []))
    except Exception:
        warning()


if __name__ == '__main__':
    main()
