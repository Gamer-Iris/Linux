######################################################################################################################################################
# ファイル   : trial_control.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""101に所有記録と判定器を残し、試験機の寿命を制限する。"""
import contextlib
import json
import os
from pathlib import Path
import re
import shutil
import shlex
import subprocess
import uuid
import time

from core.automation_runtime import private_write
from confirmation.game.trial_watch import guard, LIMIT
from core.operations_runtime import Remote
from confirmation.recovery.confirmation_machine import virtual_machines
from security.ssh_keys import SetupError

HERE = Path(__file__).parent
HOST = 'pve-01'
JOURNAL = 'game-trial-cleanup.json'


######################################################################################################################################################
# host 関数
# 承認した実行部だけをホスト側で呼び出す。
######################################################################################################################################################
def host(remote, record, action, cloud=None):
    source = (HERE / 'trial_host.py').read_text(encoding='utf-8')
    run, pool = record['run'], record['pool']
    timer = f", {source!r}, {LIMIT['seconds']}" if action == 'boot' else ''
    script = "python3 - <<'TRIAL'\n" + source + f"\nmain({action!r}, {run!r}, {pool!r}, {cloud!r}{timer})\nTRIAL\n"
    result = remote.run(HOST, script, timeout={'boot': 620, 'cleanup': 390}.get(action, 60), read_only=action == 'check')
    response = json.loads(result.stdout)
    if action == 'cleanup' and not response.get('deferred') and response.get('removed') != run:
        raise SetupError('試験機の回収を確認できません')
    return response


######################################################################################################################################################
# check_rows 関数
# 不足分を単位付きで残し、101の移設と計画外のVMも拒否する。
######################################################################################################################################################
def check_rows(settings, result):
    if result.get('error'):
        raise SetupError(result['error'])
    if result.get('lack'):
        raise SetupError('試験機の不足量 ' + json.dumps(result['lack'], ensure_ascii=False))
    if not virtual_machines(settings['proxmox']['vms'], result['rows']):
        raise SetupError('H01-03の3台と配置が一致しません')


######################################################################################################################################################
# recover 関数
# 残存時は起動時にも同じ記録で再試行し、確認できなければ印を残す。
######################################################################################################################################################
def recover(settings, state):
    path = state / JOURNAL
    if path.is_symlink():
        raise SetupError('回収記録が不正です')
    if not path.exists():
        return False
    from confirmation.recovery.confirmation_operations import private_json
    record = private_json(path)
    if not re.fullmatch('[a-f0-9]{32}', record['run']) or record['pool'] != settings['storage']['rbd_pool'] or record['vmid'] != 904:
        raise SetupError('試験機の識別が一致しません')
    result = host(Remote(settings), record, 'cleanup')
    if result.get('deferred'):
        raise SetupError('101がpve-01にいないため回収を延期します')
    folder = state / ('trial-' + record['run'])
    if folder.exists():
        shutil.rmtree(folder)
    path.unlink()
    check_rows(settings, result)
    return True


######################################################################################################################################################
# transfer 関数
# 読取り専用媒体の材料だけを専用フォルダへ転送する。
######################################################################################################################################################
def transfer(remote, record, folder):
    sudo, prefix = remote.root(HOST)
    tag = record['run'] + ':' + record['pool']
    target = '/var/lib/linux-setup/game-trial'
    script = f"""cd {target} && test "$(cat owner)" = '{tag}' && exec tar -xf - --no-same-owner -C input"""
    with subprocess.Popen(remote.base(HOST) + [sudo + " bash -c " + shlex.quote(script)], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) as process:
        try:
            process.stdin.write(prefix)
            process.stdin.flush()
            subprocess.run(['tar', '-cf', '-', '-C', str(folder), '.'], stdout=process.stdin, timeout=300, check=True)
            process.stdin.close()
            if process.wait(timeout=30):
                raise SetupError('入力媒体の転送失敗')
        finally:
            process.kill()


######################################################################################################################################################
# Channelクラス
# シリアル接続と今回の起動を結び、応答の順序と長さを検査する。
######################################################################################################################################################
class Channel:
    ##################################################################################################################################################
    # __init__メソッド
    # 起動印と版の一致を確認する。
    ##################################################################################################################################################
    def __init__(self, process, identity):
        self.process = process
        self.sequence = 0
        self.identity, zero, ready = self.read()
        if self.identity[:-1] != identity or str(uuid.UUID(self.identity[-1])) != self.identity[-1] or zero != 0 or ready is not True:
            raise SetupError('隔離試験の起動識別が一致しません')

    ##################################################################################################################################################
    # readメソッド
    # 途中で切れた応答を拒否する。
    ##################################################################################################################################################
    def read(self):
        raw = self.process.stdout.readline(32769)
        if not raw.endswith(b'\n') or len(raw) > 32768:
            raise SetupError('隔離試験の応答がありません')
        value = json.loads(raw)
        if value == {'error': 'oom'}:
            raise SetupError('隔離試験の中断 904でOOMを検出')
        return value

    ##################################################################################################################################################
    # callメソッド
    # 毎回新しい照合値を送る。
    ##################################################################################################################################################
    def call(self, operation, role='', data=None):
        self.sequence += 1
        token = [self.identity, self.sequence, uuid.uuid4().hex]
        self.process.stdin.write(json.dumps([*token, operation, role, data]).encode() + b'\n')
        self.process.stdin.flush()
        response = self.read()
        if not isinstance(response, list) or len(response) != 4 or response[:3] != token or type(response[1]) is not int:
            raise SetupError('隔離試験の応答が一致しません')
        result = response[-1]
        if operation != 'read' and result is not True:
            raise SetupError('試験機の処理が完了していません')
        return result


######################################################################################################################################################
# channel 関数
# 仮想シリアル経由で観測値だけを受け取る。
######################################################################################################################################################
@contextlib.contextmanager
def channel(remote, record, identity):
    sudo, prefix = remote.root(HOST)
    relay = (HERE / 'trial_host.py').read_text(encoding='utf-8') + "\nmain('relay', %r, %r)" % (record['run'], record['pool'])
    with subprocess.Popen(remote.base(HOST) + [sudo + ' python3 -c ' + shlex.quote(relay)], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as process:
        try:
            process.stdin.write(prefix)
            process.stdin.flush()
            yield Channel(process, identity)
        finally:
            process.kill()


######################################################################################################################################################
# execute 関数
# 応答が失われても回収できるよう作成より先に所有を記録する。
######################################################################################################################################################
def execute(settings, state, stage, connect, peaks=None):
    from confirmation.run import confirmation_capture as capture
    started = time.monotonic()
    ticket = capture.start(settings, state, 'R07-01')
    if recover(settings, state):
        raise SetupError('前回の試験機を回収したため今回は開始しません')
    if any((state / name).exists() for name in ('minecraft/configuration-pending.json', 'publication-test.json', 'game-stopping')):
        raise SetupError('保守処理が残っています')
    if any(path.name not in ('confirmation-notification-pending.json', 'confirmation-ci-pending.json') for path in state.glob('*-pending.json')) or (state / 'minecraft-control.json').exists():
        raise SetupError('保守処理が残っています')
    remote = Remote(settings)
    record = {'vmid': 904, 'pool': settings['storage']['rbd_pool'], 'run': uuid.uuid4().hex}
    check_rows(settings, host(remote, record, 'check'))
    free = shutil.disk_usage(state).free
    if free < 10 << 30:
        raise SetupError('101一時領域の不足MiB ' + str(((10 << 30) - free + 1048575) // 1048576))
    folder = state / ('trial-' + record['run'])
    private_write(state / JOURNAL, json.dumps(record))
    if os.name == 'posix':
        handle = os.open(state, os.O_RDONLY)
        try:
            os.fsync(handle)
        finally:
            os.close(handle)
    try:
        with guard(settings, remote, {} if peaks is None else peaks):
            folder.mkdir(mode=0o700)
            plan, cloud = stage(folder, record)
            check_rows(settings, host(remote, record, 'reserve'))
            transfer(remote, record, folder)
            if host(remote, record, 'boot', cloud) != {'started': record['run']}:
                raise SetupError('試験機が起動しません')
            with channel(remote, record, plan['identity']) as guest:
                guest.call('verify')
                if peaks is not None:
                    peaks['verified_boot'] = True
                result = connect(guest)
                guest.call('verify')
                if peaks is not None:
                    peaks['verified_isolation'] = True
                return result
    finally:
        ended = time.monotonic()
        removed = recover(settings, state)
        capture.finish(settings, state, ticket, dict(reclaimed=removed, pending=(state / JOURNAL).exists(), elapsed=ended - started))
        if peaks is not None:
            peaks.update(elapsed=ended-started, cleanup=time.monotonic()-ended, removed=removed)


######################################################################################################################################################
# absent 関数
# 回収後に管理機の記録と物理機のVM・ディスク・媒体を再確認する。
######################################################################################################################################################
def absent(settings, state):
    if (state / JOURNAL).exists() or any(state.glob('trial-*')):
        return False
    record = {'pool': settings['storage']['rbd_pool'], 'run': uuid.uuid4().hex}
    observed = host(Remote(settings), record, 'check')
    return not observed.get('error') and virtual_machines(settings['proxmox']['vms'], observed['rows'])
