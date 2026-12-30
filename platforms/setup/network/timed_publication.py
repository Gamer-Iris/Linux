######################################################################################################################################################
# ファイル   : timed_publication.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""公開前に2台のworkerへ独立した閉鎖予約を置く。"""
import base64
import datetime
import getpass
import json
from pathlib import Path
import re
import shlex
import time
import uuid

from core.automation_runtime import private_write; from core.automation_runtime import privileged
from core.operations_runtime import Remote
from security.ssh_keys import SetupError

ROOT = Path(__file__).resolve().parents[3]




HERE = Path(__file__).resolve().parents[1]
REMOTE = '/var/lib/linux-publication-test'
WORKERS = ('ubuntu-201', 'ubuntu-301')


######################################################################################################################################################
# encode 関数
# 転送用スクリプトに埋める内容を標準入力だけで運ぶ。
######################################################################################################################################################
def encode(value):
    return base64.b64encode(value if isinstance(value, bytes) else value.encode()).decode()


######################################################################################################################################################
# units 関数
# 絶対期限と定期再試行を併用し、再起動時はkubeletより先に閉じる。
######################################################################################################################################################
def units(deadline):
    when = datetime.datetime.fromtimestamp(deadline, datetime.timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')
    service = f'''[Unit]
Description=Close temporary publication
After=containerd.service network-online.target
[Service]
Type=oneshot
ExecStart=/usr/bin/python3 {REMOTE}/guard.py
TimeoutStartSec=360
'''
    timer = f'''[Unit]
Description=Temporary publication deadline
[Timer]
OnCalendar={when}
OnUnitInactiveSec=30s
AccuracySec=1s
Persistent=true
[Install]
WantedBy=timers.target
'''
    boot = f'''[Unit]
Description=Close temporary publication before Kubernetes starts
Before=kubelet.service
After=local-fs.target linux-node-guard.service
Requires=linux-node-guard.service
[Service]
Type=oneshot
ExecStart=/usr/bin/python3 {REMOTE}/guard.py boot
RemainAfterExit=yes
[Install]
WantedBy=multi-user.target
'''
    return {
        'linux-publication-test.service': service,
        'linux-publication-test.timer': timer,
        'linux-publication-test-boot.service': boot
    }


######################################################################################################################################################
# prepare_script 関数
# 既存の控えを上書きせず、閉鎖用資材だけを配る。
######################################################################################################################################################
def prepare_script(settings, record):
    files = {
        'record.json': json.dumps(record), 'guard.py': (ROOT / 'platforms/setup/network/publication_guard.py').read_bytes(),
        'notice.json': json.dumps({'url': settings.get('discord', {}).get('url', '') if settings.get('features', {}).get('discord', True) else ''})
    }
    script = f'''test ! -e {REMOTE}
command -v nft >/dev/null
test "$(uname -m)" = x86_64
test "$(date +%s)" -lt {record['deadline']}
'''
    for name in units(record['deadline']):
        script += f'test ! -e /etc/systemd/system/{name}\n'
    script += f'''test ! -e /etc/systemd/system/containerd.service.d/linux-publication-test.conf
if nft list table inet linux_publication_test >/dev/null 2>&1; then exit 1; fi
nft -j list ruleset | python3 -c 'import json,sys; assert not any("flowtable" in item for item in json.load(sys.stdin)["nftables"])'
install -d -m 700 {REMOTE}
'''
    for name, value in files.items():
        script += f"printf '%s' '{encode(value)}' | base64 -d > {REMOTE}/{name}\n"
    script += f'''python3 -c 'import runpy; print(runpy.run_path("{REMOTE}/guard.py")["rules"]())' > {REMOTE}/block.nft
nft -c -f {REMOTE}/block.nft
'''
    for name, contents in units(record['deadline']).items():
        script += f"test ! -e /etc/systemd/system/{name}\nprintf '%s' '{encode(contents)}' | base64 -d > /etc/systemd/system/{name}\n"
    script += '''systemctl daemon-reload
systemctl enable linux-publication-test-boot.service >/dev/null
systemctl enable --now linux-publication-test.timer >/dev/null
systemctl is-active --quiet linux-publication-test.timer
systemctl is-enabled --quiet linux-publication-test-boot.service
'''
    script += '''install -d -m 755 /etc/systemd/system/containerd.service.d
test ! -e /etc/systemd/system/containerd.service.d/linux-publication-test.conf
cat > /etc/systemd/system/containerd.service.d/linux-publication-test.conf <<'UNIT'
[Unit]
Requires=linux-publication-test-boot.service
After=linux-publication-test-boot.service
UNIT
systemctl daemon-reload
'''
    return script


######################################################################################################################################################
# netfilter_compatible 関数
# API設定と実行中Felixの上書きを確認し、netfilterを迂回する構成では公開しない。
######################################################################################################################################################
def netfilter_compatible():
    from apps import resource, kubectl
    configurations = resource('felixconfigurations.crd.projectcalico.org')['items']
    if any(value.get('spec', {}).get('bpfEnabled', False) is not False for value in configurations):
        raise SetupError('ゲームの公開制御にはCalicoのnetfilter経路が必要です')
    pods = json.loads(kubectl('-n', 'kube-system', 'get', 'pods', '-l', 'k8s-app=calico-node', '-o', 'json').stdout)['items']
    if {pod['spec'].get('nodeName') for pod in pods} != {'ubuntu-101', *WORKERS}:
        raise SetupError('全nodeのCalicoを確認できません')
    from core.automation_runtime import parallel_failures
    checks = {}
    for index, pod in enumerate(pods):
        name = pod['metadata']['name']
        checks[index] = lambda name=name: kubectl('-n', 'kube-system', 'exec', name, '-c', 'calico-node', '--', 'sh', '-ec', 'test "${FELIX_BPFENABLED:-false}" = false; test -z "${FELIX_CONFIGFILE:-}"; test ! -f /etc/calico/felix.cfg')
    if parallel_failures(checks):
        raise SetupError('各nodeのCalicoの設定を確認できません')


######################################################################################################################################################
# arm 関数
# 片方でも予約できなければ公開せず、中断記録を残す。
######################################################################################################################################################
def arm(settings, state, minutes):
    if type(minutes) is not int or not 1 <= minutes <= 60:
        raise SetupError('試験公開の時間は1〜60分で指定してください')
    record_path = state / 'publication-test.json'
    if record_path.exists():
        raise SetupError('前の時限公開をunpublishで閉じてから再実行してください')
    from apps import resource
    netfilter_compatible()
    record = {
        'run': uuid.uuid4().hex, 'deadline': int(time.time()) + minutes * 60,
        'cluster_uid': resource('namespace', 'kube-system')['metadata']['uid']
    }
    private_write(record_path, json.dumps(record))
    remote = Remote(settings)
    for worker in WORKERS:
        remote.run(worker, prepare_script(settings, dict(record, worker=worker)), timeout=600)
    if time.time() >= record['deadline']:
        raise SetupError('閉鎖予約の準備中に期限になりました。公開せずunpublishで戻してください')
    directory = Path('/etc/systemd/system')
    home = Path.home()
    if any(char in str(HERE) + str(home) + getpass.getuser() for char in '\r\n"%'):
        raise SetupError('閉鎖予約の実行パスを確認できません')
    when = datetime.datetime.fromtimestamp(record['deadline'], datetime.timezone.utc).strftime('%Y-%m-%d %H:%M:%S UTC')
    service = f'''[Unit]
Description=Save temporary publication closure {record['run']}
[Service]
Type=oneshot
User={getpass.getuser()}
Environment="HOME={home}"
Environment="PATH={home}/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
Environment="LINUX_TIMED_STOP=1"
ExecStart=/usr/bin/python3 "{HERE}/network/publication.py" unpublish
Restart=on-failure
RestartSec=30
'''
    timer = f'''[Unit]
Description=Temporary publication closure {record['run']}
[Timer]
OnCalendar={when}
AccuracySec=1s
Persistent=true
[Install]
WantedBy=timers.target
'''
    for suffix, value in (('service', service), ('timer', timer)):
        path = directory / ('linux-publication-test.' + suffix)
        if path.exists():
            raise SetupError('同名の閉鎖予約があります。公開しません')
        privileged(settings, ['install', '-m', '0644', '/dev/stdin', str(path)], data=value.encode())
    privileged(settings, ['systemctl', 'daemon-reload'])
    privileged(settings, ['systemctl', 'enable', '--now', 'linux-publication-test.timer'])
    return record['deadline']


######################################################################################################################################################
# finish 関数
# ゲームとTunnelの停止を確認した後で時限公開の遮断を片付ける。
######################################################################################################################################################
def finish(settings, state):
    path = state / 'publication-test.json'
    if not path.exists():
        return
    record = json.loads(path.read_text())
    if not re.fullmatch('[a-f0-9]{32}', record.get('run', '')):
        raise SetupError('時限公開の識別子が正しくありません')
    from apps import resource
    if record['cluster_uid'] != resource('namespace', 'kube-system')['metadata']['uid']:
        raise SetupError('時限公開のクラスタが違います。保護設定を残します')
    remote = Remote(settings)
    for worker in WORKERS:
        script = '''if [ -e {REMOTE}/record.json ]; then
python3 - <<'PY'
import json,pathlib
p=pathlib.Path('{REMOTE}')
assert not p.is_symlink()
r=json.loads((p/'record.json').read_text())
assert r['run']=={run!r} and r['worker']=={worker!r}
pending=p/'notice-pending'
print(pending.stat().st_mtime_ns if pending.exists() else 0)
PY
else
    echo 0
fi
'''.format(REMOTE=REMOTE, run=record['run'], worker=worker)
        checked = remote.run(worker, script, read_only=True)
        stamp = int(checked.stdout.strip())
        if stamp:
            from maintenance.health_operations import security_notify
            security_notify(settings, 'confirmation', 'FAILED', worker + 'で時限公開の遮断に失敗した記録があります。管理側で閉鎖を確認しました')
        script = '''if [ -e {REMOTE}/record.json ]; then
python3 - <<'PY'
import json,pathlib
p=pathlib.Path('{REMOTE}')
assert not p.is_symlink()
r=json.loads((p/'record.json').read_text())
assert r['run']=={run!r} and r['worker']=={worker!r}
pending=p/'notice-pending'
if pending.exists():
    assert {stamp} and pending.stat().st_mtime_ns=={stamp}
    pending.unlink()
PY
for unit in linux-publication-test.timer linux-publication-test-boot.service linux-publication-test.service; do
    if [ -e "/etc/systemd/system/$unit" ]; then systemctl disable --now "$unit" >/dev/null; fi
done
if nft list table inet linux_publication_test >/dev/null 2>&1; then
    test "$(cat {REMOTE}/blocked)" = {quoted_run}
    nft delete table inet linux_publication_test
fi
rm -f {REMOTE}/notice.json
rm -f /etc/systemd/system/containerd.service.d/linux-publication-test.conf
for unit in linux-publication-test.timer linux-publication-test.service linux-publication-test-boot.service; do rm -f "/etc/systemd/system/$unit"; done
mv {REMOTE} {REMOTE}-{run}-closed
systemctl daemon-reload
fi
'''.format(REMOTE=REMOTE, run=record['run'], worker=worker, stamp=stamp, quoted_run=shlex.quote(record['run']))
        remote.run(worker, script)
    for suffix in ('service', 'timer'):
        unit = Path('/etc/systemd/system') / ('linux-publication-test.' + suffix)
        if unit.exists():
            if unit.is_symlink() or record['run'] not in unit.read_text(encoding='utf-8'):
                raise SetupError('管理VMの閉鎖予約の所有記録が一致しません')
            if suffix == 'timer':
                privileged(settings, ['systemctl', 'disable', '--now', unit.name])
            privileged(settings, ['rm', '--', str(unit)])
    privileged(settings, ['systemctl', 'daemon-reload'])
    path.unlink()
