######################################################################################################################################################
# ファイル   : confirmation_receipts.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""秘密を除いたPCの完了記録を、現在の機器と照合する。"""
from datetime import datetime, timezone
import json
from pathlib import Path
import re

from apps import kubectl
from core.automation_runtime import command; from core.automation_runtime import private_write
from core.operations_runtime import Remote
from security.ssh_keys import SetupError
from confirmation.recovery.confirmation_operations import private_json
from confirmation.run.confirmation_readonly import old_key_rejected




HOSTS = tuple(sorted(['pve-0' + str(i) for i in range(1, 7)] + ['ubuntu-101', 'ubuntu-201', 'ubuntu-301']))
CHECKS = dict(zip(('check_prerequisites', 'check_not_root', 'check_settings', 'check_git_checkout', 'check_roles', 'check_inventory', 'check_ssh', 'check_appnotice', 'check_github_api_permissions', 'check_build_dependency_connectivity', 'check_argocd_key', 'check_rook_env', 'check_ansible_ping', 'check_supported_k8s_platforms', 'check_k8s_firewall'), ('必要な道具', '作業ユーザー', '設定項目', '取得済みの資材', '構築用の処理', '機器の一覧', 'SSHの接続', '通知の準備', '登録先の権限', '配布元への接続', '配備用の鍵', '保存領域の準備', '管理命令の到達', '対応するOSと構成', 'クラスタの通信条件')))


######################################################################################################################################################
# exact 関数
# 余分な秘密の項目や不足を受け入れない。
######################################################################################################################################################
def exact(value, fields):
    if not isinstance(value, dict) or set(value) != set(fields):
        raise SetupError('記録の項目が不足または過剰です')


######################################################################################################################################################
# fingerprint 関数
# 公開鍵そのものではなくOpenSSHの検証値だけを受け取る。
######################################################################################################################################################
def fingerprint(value):
    return isinstance(value, str) and re.fullmatch(r'SHA256:[A-Za-z0-9+/]{43}', value) is not None


######################################################################################################################################################
# validate 関数
# 完了、対象、日時と実行の所属を全て確認する。
######################################################################################################################################################
def validate(value, kind, run):
    fields = {'schema', 'kind', 'run', 'commit', 'started_at', 'completed_at', 'complete', 'hosts'}
    fields |= {'checks'} if kind == 'precheck' else {'fingerprints', 'copies_verified', 'connections_verified', 'server_private_absent'} if kind == 'keys' else {'cluster_uid', 'machine_ids', 'fingerprints', 'steps_total', 'steps_completed'}
    exact(value, fields)
    if value['schema'] != 1 or value['kind'] != kind or value['run'] != run or not re.fullmatch('test-[a-f0-9]{32}', run) or not re.fullmatch('[a-f0-9]{40}', value['commit']):
        raise SetupError('記録の所属が違います')
    if value['complete'] is not True or value['hosts'] != list(HOSTS):
        raise SetupError('九台の完了記録が必要です')
    start, end = [datetime.fromisoformat(value[key]) for key in ('started_at', 'completed_at')]
    if start.tzinfo is None or end.tzinfo is None or not start <= end <= datetime.now(timezone.utc):
        raise SetupError('記録の日時が不正です')
    if kind != 'precheck':
        exact(value['fingerprints'], HOSTS)
        if not all(fingerprint(item) for item in value['fingerprints'].values()) or len(set(value['fingerprints'].values())) != 9:
            raise SetupError('公開鍵の検証値が不正です')
    if kind == 'keys':
        exact(value['connections_verified'], HOSTS)
        if type(value['copies_verified']) is not int or value['copies_verified'] != 1 or not all(item is True for item in value['connections_verified'].values()) or value['server_private_absent'] is not True:
            raise SetupError('保存と削除の確認が完了していません')
    if kind == 'teardown':
        exact(value['machine_ids'], HOSTS[:6])
        if not all(re.fullmatch('[a-f0-9]{64}', item) for item in value['machine_ids'].values()) or len(set(value['machine_ids'].values())) != 6 or not re.fullmatch('[a-f0-9-]{36}', value['cluster_uid']):
            raise SetupError('解体した機器の識別が不正です')
        if type(value['steps_total']) is not int or value['steps_total'] <= 0 or value['steps_completed'] != value['steps_total']:
            raise SetupError('解体が途中です')
    return value


######################################################################################################################################################
# precheck 関数
# 前提と検査を一対一で照合し、余り・欠落・重複・失敗を拒否する。
######################################################################################################################################################
def precheck(value):
    rows = value['checks']
    if not isinstance(rows, list):
        return False
    for row in rows:
        exact(row, {'id', 'prerequisite', 'status'})
    return len(rows) == len(CHECKS) and len({row['id'] for row in rows}) == len(CHECKS) and {row['id']: row['prerequisite'] for row in rows} == CHECKS and all(row['status'] == 'OK' for row in rows)


######################################################################################################################################################
# observe 関数
# 現在の公開鍵の検証値、許可された鍵、機器の識別だけを読む。
######################################################################################################################################################
def observe(settings):
    remote = Remote(settings)
    result = {'fingerprints': {}, 'authorized': {}, 'machine_ids': {}}
    controller = command(['ssh-keygen', '-E', 'sha256', '-lf', str(Path.home() / '.ssh/id_ed25519.pub')]).stdout.decode().split()[1]
    if not fingerprint(controller):
        raise SetupError('自動構築用の公開鍵を読めません')
    for name in HOSTS:
        for field, path in [('authorized', 'authorized_keys')]:
            raw = command(remote.base(name) + ['ssh-keygen -E sha256 -lf "$HOME/.ssh/' + path + '"']).stdout.decode()
            values = [line.split()[1] for line in raw.splitlines()]
            if not values or not all(fingerprint(value) for value in values) or (field == 'fingerprints' and len(values) != 1):
                raise SetupError('公開鍵の検証値を読めません')
            result[field][name] = values[0] if field == 'fingerprints' else values
        login = set(result['authorized'][name]) - {controller}
        if len(login) != 1:
            raise SetupError('機器固有のログイン鍵を一意に確認できません')
        result['fingerprints'][name] = login.pop()
        if name.startswith('pve-'):
            result['machine_ids'][name] = command(remote.base(name) + ['sha256sum /etc/machine-id']).stdout.decode().split()[0]
    result['cluster_uid'] = json.loads(kubectl('get', 'namespace', 'kube-system', '-o', 'json').stdout)['metadata']['uid']
    return result


######################################################################################################################################################
# absent 関数
# 原本が削除するサーバーの秘密鍵と設定原本の不存在だけを確認する。
######################################################################################################################################################
def absent(settings):
    paths = ['/root/linux-setup/login-keys/' + name + '/id_ed25519' for name in HOSTS] + ['/root/Linux/platforms/settings/settings_secret.yml']
    script = '\n'.join('if test -e ' + path + ' || test -L ' + path + '; then exit 1; fi' for path in paths) + '\nprintf absent\n'
    return Remote(settings).run('pve-01', script).stdout.strip() == b'absent'


######################################################################################################################################################
# reject_old 関数
# 旧鍵の検証値を記録と照合してから、既存H03の拒否検査を使う。
######################################################################################################################################################
def reject_old(settings, directory, expected):
    result = True
    for index, name in enumerate(HOSTS, 1):
        key = directory / name / 'id_ed25519'
        if key.is_symlink() or not key.is_file() or key.stat().st_mode & 0o077:
            raise SetupError('旧鍵の所有者限定ファイルが必要です')
        public = command(['ssh-keygen', '-y', '-P', '', '-f', str(key)]).stdout
        actual = command(['ssh-keygen', '-E', 'sha256', '-lf', '-'], data=public).stdout.decode().split()[1]
        if actual != expected[name]:
            raise SetupError('旧鍵と記録が違います')
        number = 'H03-' + str(index).zfill(2)
        result = old_key_rejected(settings, key, number)[number] and result
    return result


######################################################################################################################################################
# cleanup 関数
# 秘密を含まない処理中の記録だけを所属確認後に消す。
######################################################################################################################################################
def cleanup(state):
    path = state / 'confirmation-pc-pending.json'
    if path.exists():
        saved = private_json(path)
        exact(saved, {'run', 'kind'})
        if saved['kind'] not in ('keys', 'precheck', 'teardown') or not re.fullmatch('test-[a-f0-9]{32}', saved['run']):
            raise SetupError('後片付け記録の所属が違います')
        path.unlink()
        if path.exists():
            raise SetupError('処理中の記録が残っています')


######################################################################################################################################################
# exercise 関数
# PCの記録と実機を結び付け、失敗時も処理中の記録を片付ける。
######################################################################################################################################################
def exercise(settings, state, path, kind, run, old_keys=None, protected=False):
    numbers = {'keys': ['H03-10'], 'precheck': ['R01-01'], 'teardown': ['R02-01', 'R02-02']}[kind]
    result = {number: {'status': '未確認', 'reason': '必要な完了記録または実機の応答を確認できません'} for number in numbers}
    pending = state / 'confirmation-pc-pending.json'
    if pending.exists() or pending.is_symlink():
        raise SetupError('前の記録照合の後片付けが必要です')
    try:
        value = validate(private_json(path), kind, run)
        private_write(pending, json.dumps({'run': run, 'kind': kind}))
        if kind == 'precheck':
            statuses = [precheck(value)]
        else:
            current = observe(settings)
            if kind == 'keys':
                statuses = [current['fingerprints'] == value['fingerprints'] and all(value['fingerprints'][name] in current['authorized'][name] for name in HOSTS) and absent(settings)]
            else:
                denied = reject_old(settings, old_keys, value['fingerprints']) if old_keys else False
                statuses = rebuild_statuses(value, current, protected, denied)
        result = {number: {'status': 'OK' if valid else 'NG', 'reason': '' if valid else '完了記録と現在の状態が一致しません'} for number, valid in zip(numbers, statuses)}
    except Exception:
        pass
    finally:
        cleanup(state)
    return result


######################################################################################################################################################
# rebuild_statuses 関数
# 解体前後の識別・保護対象・新旧の鍵の応答から二項目を判定する。
######################################################################################################################################################
def rebuild_statuses(value, current, protected, denied):
    changed = current['cluster_uid'] != value['cluster_uid'] and bool(re.fullmatch('[a-f0-9-]{36}', current['cluster_uid']))
    machines = current['machine_ids'] == value['machine_ids']
    renewed = len(set(current['fingerprints'].values())) == 9 and all(fingerprint(current['fingerprints'][name]) and current['fingerprints'][name] not in value['fingerprints'].values() and current['fingerprints'][name] in current['authorized'][name] for name in HOSTS)
    removed = all(not set(value['fingerprints'].values()).intersection(current['authorized'][name]) for name in HOSTS)
    return [changed and machines and protected, changed and renewed and removed and denied]


######################################################################################################################################################
# protected_after 関数
# 解体の後に同じ資材で確認した保護対象の結果だけを使う。
######################################################################################################################################################
def protected_after(state, path, run):
    from confirmation.run.confirmation_results import latest
    from confirmation.run.confirmation_automatic import revision
    from confirmation.run.confirmation_suite import catalog
    try:
        receipt = validate(private_json(path), 'teardown', run)
        result = next(row for row in latest(state, catalog()) if row['id'] == 'H02-01')
        completed = datetime.fromisoformat(receipt['completed_at'])
        observed = datetime.fromisoformat(result['at'].replace('Z', '+00:00'))
        return result['result'] == 'OK' and result['commit'] == revision() and completed <= observed <= datetime.now(timezone.utc)
    except Exception:
        return False
