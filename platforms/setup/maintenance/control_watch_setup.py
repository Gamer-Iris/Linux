######################################################################################################################################################
# ファイル   : control_watch_setup.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

# [環境設定エリア]
######################################################################################################################################################
import ipaddress
import json
from pathlib import Path
import time
import uuid

from core.operations_runtime import Remote
from maintenance import control_watch as watch
from network.timed_publication import WORKERS, encode
from security.ssh_keys import SetupError

# [定数定義エリア]
HOME = watch.HOME.as_posix()
UNIT = 'linux-control-watch.service'
LINK = '/etc/systemd/system/' + UNIT
OWNED = f'''test "$(realpath -e {HOME})" = {HOME}
test "$(stat -c %u:%a {HOME})" = 0:755
cmp -s /etc/machine-id {HOME}/owner
'''
ACTIVE = f'''test "$(realpath -e {LINK})" = {HOME}/{UNIT}
systemctl is-enabled --quiet {UNIT}
systemctl is-active --quiet {UNIT}
'''
SERVICE = f'''[Unit]
Description=Control plane availability
Wants=network-online.target
After=network-online.target

[Service]
DynamicUser=yes
StateDirectory=linux-control-watch
StateDirectoryMode=0700
UMask=0077
LoadCredential=url:{HOME}/url
ProtectSystem=strict
ProtectHome=yes
NoNewPrivileges=yes
RestrictAddressFamilies=AF_INET AF_UNIX AF_NETLINK
LimitCORE=0
Restart=always
RestartSec=5
ExecStart=/usr/bin/python3 -Es {HOME}/control_watch.py {{target}}

[Install]
WantedBy=multi-user.target
'''

# [処理内容エリア]


######################################################################################################################################################
# write 関数
# 標準入力で渡した内容だけを専用フォルダ内で置き換える。
######################################################################################################################################################
def write(name, value, mode='644'):
    return f'''test ! -L {HOME}/.{name}.new
base64 -d > {HOME}/.{name}.new <<'DATA'
{encode(value)}
DATA
chmod {mode} {HOME}/.{name}.new
if [[ ! -L {HOME}/{name} && "$(stat -c '%u:%a' {HOME}/{name} 2>/dev/null)" == 0:{mode} ]] && cmp -s {HOME}/.{name}.new {HOME}/{name}; then
    unlink {HOME}/.{name}.new
else
    mv -T {HOME}/.{name}.new {HOME}/{name}
    {'changed=1' if name != 'maintenance' else ''}
fi
'''


######################################################################################################################################################
# install 関数
# 設定全文や管理鍵を渡さず、参加済みの機器の公開証明書を使う。
######################################################################################################################################################
def install(settings):
    remote = Remote(settings)
    target = str(ipaddress.IPv4Address(remote.hosts['ubuntu-101']['ip']))
    enabled = settings.get('features', {}).get('discord', True)
    url = watch.destination(settings['discord']['url']) if enabled else ''
    service = SERVICE.format(target=target if enabled else target + ' --offline')
    script = f'''test -s /etc/kubernetes/pki/ca.crt
if ! test -x /usr/bin/ping; then
    DEBIAN_FRONTEND=noninteractive apt-get install -y --no-remove iputils-ping </dev/null
fi
test -x /usr/bin/curl
if test -L {LINK}; then
    test "$(realpath -e {LINK})" = {HOME}/{UNIT}
else
    test ! -e {LINK}
fi
if ! test -e {HOME}; then
    staging=$(mktemp -d /etc/.linux-control-watch-XXXXXXXX)
    install -m 600 /etc/machine-id "$staging/owner"
    chmod 755 "$staging"
    mv -T "$staging" {HOME}
fi
''' + OWNED
    script += f'''install -d -m 755 {HOME}/empty
changed=0
if ! cmp -s /etc/kubernetes/pki/ca.crt {HOME}/ca.crt; then
    install -m 644 /etc/kubernetes/pki/ca.crt {HOME}/ca.crt
    changed=1
fi
'''
    script += write('control_watch.py', Path(__file__).with_name('control_watch.py').read_bytes())
    script += write('appNotice.py', (Path(__file__).resolve().parents[2] / 'appnotice/appNotice.py').read_bytes())
    script += write('url', url, '600') + write(UNIT, service)
    script += f'''test ! -L {HOME}/url
test "$(stat -c %u:%a {HOME}/url)" = 0:600
cmp -s {HOME}/url <(base64 -d <<'DATA'
{encode(url)}
DATA
)
systemctl enable {HOME}/{UNIT}
systemctl daemon-reload
if [[ "$changed" == 1 ]] || ! systemctl is-active --quiet {UNIT}; then
    systemctl restart {UNIT}
fi
''' + ACTIVE
    for worker in WORKERS:
        remote.run(worker, script, timeout=180)


######################################################################################################################################################
# planned 関数
# 同じ作業の再開では期限を延ばさず、配布失敗時も監視を続ける。
######################################################################################################################################################
def planned(remote, record, save, *, finish=False):
    if 'watch' not in record:
        if finish:
            return
        start = int(time.time())
        record['watch'] = dict(target='ubuntu-101', id=uuid.uuid4().hex, start=start, end=start + watch.WINDOW)
        save()
    plan = record['watch']
    raw = json.dumps(plan, sort_keys=True)
    path = HOME + '/maintenance'
    # 復帰直後は古い失敗で通知しないよう、次の検査までに期限を縮める。
    end = min(plan['end'], int(time.time()) + 60)
    close = write('maintenance', json.dumps(dict(plan, end=end), sort_keys=True)) if finish else f'unlink {path}\n'
    clear = f'''if test -f {path} && cmp -s {path} <(base64 -d <<'DATA'
{encode(raw)}
DATA
); then
{close}fi
'''
    script = clear if finish else ACTIVE + write('maintenance', raw) + f'cat {path}\n'
    for worker in WORKERS:
        try:
            result = remote.run(worker, OWNED + script, timeout=20)
            if not finish and result.stdout != raw.encode():
                remote.run(worker, OWNED + clear, timeout=20)
                raise SetupError('予定の受領を確認できません')
        except (OSError, SetupError):
            print(worker + ' の停止予定を確認できません。見張りは期限を延ばさず継続します', flush=True)


######################################################################################################################################################
# healthy 関数
# 両機で直近の検査が完了し、送達失敗が残っていないことを調べる。
######################################################################################################################################################
def healthy(settings, *, state=None):
    remote = Remote(settings)
    script = OWNED + "trap 'echo service; exit 0' ERR\n" + ACTIVE + f'''trap 'echo permission; exit 0' ERR
test "$(stat -c %u:%a {HOME}/url)" = 0:600
test "$(systemctl show -p DynamicUser --value {UNIT})" = yes
pid=$(systemctl show -p MainPID --value {UNIT})
uid=$(stat -c %u "/proc/$pid")
test "$uid" -gt 0
trap 'echo missing; exit 0' ERR
test ! -L {watch.STATE.as_posix()}
cat {watch.STATE.as_posix()}
'''
    errors = {b'service': 'サービス停止または自動起動無効', b'permission': '実行権限または通知先の権限異常', b'missing': '検査記録を読めません'}
    ok = True
    for worker in WORKERS:
        problems = []
        reset = None
        try:
            raw = remote.run(worker, script, timeout=20, read_only=True).stdout.strip()
            if raw in errors:
                problems.append(errors[raw])
            else:
                data = watch.decode(raw)
                reset = data.get('reset')
                for route in watch.ROUTES:
                    row = data[route]
                    if not 0 <= time.time() - row['checked'] <= 90:
                        problems.append(route + 'の検査時刻異常')
                    if row.get('queue'):
                        problems.append(route + 'の通知が未送達')
                    if row['reason'] or row.get('active'):
                        print(worker + ' ' + route + ' ' + (row['reason'] or '復帰確認中'), flush=True)
                        ok = False
        except (ValueError, TypeError, KeyError, RecursionError):
            problems.append('検査記録の破損')
        except Exception:
            problems.append('接続または所有確認に失敗')
        if reset:
            print(worker + ' 見張りの検査記録を破損のため再作成しました（' + time.strftime('%Y-%m-%d %H:%M', time.localtime(reset)) + '）', flush=True)
        if problems:
            ok = False
            print(worker + ' 見張り ' + '、'.join(problems), flush=True)
        if state is not None:
            try:
                warn(settings, state, worker, problems, reset)
            except Exception:
                print(worker + ' 見張りの警告を送信または記録できませんでした', flush=True)
    return ok


######################################################################################################################################################
# warn 関数
# 停止した機器を経由せず通知し、破損は同じ退避について一度だけ知らせる。
######################################################################################################################################################
def warn(settings, state, worker, problems, reset):
    from core.automation_runtime import private_write
    from maintenance.health_operations import security_notify
    marker = state / ('watch-reset-' + worker)
    if reset and (not marker.exists() or marker.read_bytes() != str(reset).encode()):
        problems.append('破損した検査記録を再作成')
    else:
        reset = None
    if problems and settings.get('features', {}).get('discord', True):
        message = worker + ' 見張り ' + '、'.join(problems) + time.strftime('（%m月%d日 %H:%M確認）') + '運用手順「管理機の応答がないとき」'
        security_notify(dict(settings, appnotice={}), 'control-watch', 'WARNING', message)
        if '接続または所有確認に失敗' in problems:
            from confirmation.run import confirmation_records as records
            folder, key = records.storage(state, True)
            records.save(folder, key, worker + '.notice', dict(at=time.time(), uid=(state / 'cluster-uid').read_text().strip()))
        if reset:
            private_write(marker, str(reset))
