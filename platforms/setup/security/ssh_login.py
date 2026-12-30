######################################################################################################################################################
# ファイル   : ssh_login.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""SSHの新しい認証成功を数え、送信元や利用者名を通知へ含めず知らせる。"""
from pathlib import Path
import sys
import getpass
import json
import re
import time

# 直接実行でもsetupの共通部品を読み込めるよう、基点をそろえる。
sys.path.insert(0, str(next(parent for parent in Path(__file__).resolve().parents if (parent / 'setup.sh').is_file() and (parent / 'site.yml').is_file())))

from core.automation_runtime import command; from core.automation_runtime import load_settings; from core.automation_runtime import private_write; from core.automation_runtime import privileged; from core.automation_runtime import require_controller
from maintenance.health_operations import security_notify as notify
from core.operations_runtime import Remote
from security.ssh_keys import SetupError; from security.ssh_keys import with_values





QUERY = r'''export CHECK
python3 - <<'PY'
import json,os,re,subprocess,time
config=json.loads(os.environ['CHECK'])
args=['journalctl','-u','ssh.service','-u','sshd.service','-o','json','--no-pager']
if config.get('cursor'): args += ['--after-cursor',config['cursor']]
else: args += ['--since','@'+str(int(config['since']))]
result=subprocess.run(args,capture_output=True,text=True,timeout=45)
if result.returncode: raise SystemExit('SSH journal unavailable')
count=0; cursor=config.get('cursor'); first=not config.get('initialized')
for line in result.stdout.splitlines():
    row=json.loads(line);cursor=row.get('__CURSOR',cursor)
    message=row.get('MESSAGE','')
    if not isinstance(message,str) or not message.startswith('Accepted '): continue
    trusted=re.fullmatch(r'Accepted publickey for '+re.escape(config['user'])+r' from '+re.escape(config['source'])+r' port [0-9]+ ssh2: ED25519 '+re.escape(config['fingerprint']),message)
    if not trusted and not first: count+=1
print(json.dumps({'count':count,'cursor':cursor,'checked_at':time.time(),'initialized':True}))
PY
'''


######################################################################################################################################################
# LoginFailuresクラス
# 通知に出せる機器名と失敗した段階だけを渡す。
######################################################################################################################################################
class LoginFailures(SetupError):
    pass


######################################################################################################################################################
# check 関数
# 機器ごとに照会と通知を進め、失敗した機器は前回の読取位置を保つ。
######################################################################################################################################################
def check(settings, state):
    remote = Remote(settings)
    fingerprint = command(['ssh-keygen', '-lf', str(Path.home() / '.ssh/id_ed25519.pub')]).stdout.decode().split()[1]
    if not re.fullmatch(r'SHA256:[A-Za-z0-9+/]{43}', fingerprint):
        raise SetupError('自動接続の公開鍵を確認できません')
    path = state / 'ssh-login-cursors.json'
    saved = json.loads(path.read_text()) if path.exists() else {}
    from maintenance.recovery_guest import displaced
    failures = []
    for name, host in sorted(remote.hosts.items()):
        if name == 'pve-01' and displaced():
            print('移設中のためpve-01のSSH照合を保留します', flush=True)
            continue
        stage = '照会'
        try:
            prior = saved.get(name, {})
            config = dict(prior, since=prior.get('checked_at', time.time() - 60), user=host['user'], source=remote.hosts['ubuntu-101']['ip'], fingerprint=fingerprint)
            response = json.loads(remote.run(name, with_values(QUERY, CHECK=json.dumps(config)), read_only=True, timeout=60).stdout)
            if type(response.get('count')) is not int or response['count'] < 0 or not response.get('initialized'):
                raise SetupError('SSHログインの照会結果が正しくありません')
            if response['count']:
                stage = '通知'
                notify(settings, 'ssh-login', 'WARNING', name + ': 新しいSSHログイン ' + str(response['count']) + '件')
            stage = '保存'
            private_write(path, json.dumps({**saved, name: response}))
            saved[name] = response
        except Exception:
            failures.append(name + ' ' + stage)
    if failures:
        raise LoginFailures('、'.join(failures))


######################################################################################################################################################
# install 関数
# 運用開始後だけ5分ごとに照会するsystem timerを登録する。
######################################################################################################################################################
def install(settings, state):
    home = Path.home()
    script = Path(__file__).resolve()
    if any(char in str(home) + str(script) for char in '\r\n"%'):
        raise SetupError('SSH通知の実行パスが正しくありません')
    check(settings, state)
    service = f'''[Unit]
Description=Notify new SSH logins
Wants=network-online.target
After=network-online.target
ConditionPathExists={state}/operations-ready
[Service]
Type=oneshot
User={getpass.getuser()}
Environment="HOME={home}"
ExecStart=/usr/bin/python3 "{script}"
UMask=0077
TimeoutStartSec=600
'''
    timer = '[Unit]\nDescription=Check SSH logins\n[Timer]\nOnBootSec=5min\nOnUnitActiveSec=5min\n[Install]\nWantedBy=timers.target\n'
    for suffix, body in [('service', service), ('timer', timer)]:
        privileged(settings, ['install', '-m', '0644', '/dev/stdin', '/etc/systemd/system/linux-ssh-logins.' + suffix], data=body.encode())
    privileged(settings, ['systemctl', 'daemon-reload'])
    privileged(settings, ['systemctl', 'enable', '--now', 'linux-ssh-logins.timer'])


######################################################################################################################################################
# main 関数
# 専用の排他で重複を避け、失敗した機器名と段階をまとめて知らせる。
######################################################################################################################################################
def main():
    import fcntl
    settings = load_settings(Path(__file__).resolve().parents[2] / 'settings/settings_secret.yml')
    require_controller(settings)
    state = Path.home() / '.local/state/linux-setup'
    from maintenance.recovery_guest import gate
    gate('ssh-login')
    with (state / 'ssh-logins.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        from maintenance.schedules import observe, completed
        observe(settings, state, 'health')
        try:
            check(settings, state)
            completed(state, 'ssh-logins')
        except Exception as error:
            details = str(error) if isinstance(error, LoginFailures) else ''
            if details:
                from core.automation_runtime import stop_message
                stop_message('SSHログイン確認失敗: ' + details)
            notify(settings, 'ssh-login', 'FAILED', details)
            raise


if __name__ == '__main__':
    try:
        main()
    except Exception:
        raise SystemExit('SSHログインの確認を完了できませんでした')
