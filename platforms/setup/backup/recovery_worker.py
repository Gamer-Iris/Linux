######################################################################################################################################################
# ファイル   : recovery_worker.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""復旧時にAPIを使わず、worker内で通信を制限して保存を待つ。"""
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import time

GROUPS = {
    'close': {('cloudflare', 'cloudflare'), ('minecraft', 'minecraft-proxy')},
    'game': {('minecraft', 'minecraft-server1'), ('minecraft', 'minecraft-server2')},
    'database': {('mariadb-phpmyadmin', 'mariadb')}
}
RULES = b"""flush set inet linux_node_guard game_open
add table inet linux_restore_writers
flush table inet linux_restore_writers
add chain inet linux_restore_writers filter_public { type filter hook forward priority -195; policy accept; }
add rule inet linux_restore_writers filter_public iifname "cali*" meta l4proto { tcp, udp } th dport 7844 drop
add rule inet linux_restore_writers filter_public oifname "cali*" meta l4proto { tcp, udp } th sport 7844 drop
add rule inet linux_restore_writers filter_public meta l4proto { tcp, udp } th dport { 25565, 19132 } drop
add rule inet linux_restore_writers filter_public meta l4proto { tcp, udp } th sport { 25565, 19132 } drop
"""


######################################################################################################################################################
# run 関数
# 端末へコンテナの応答を流さない。
######################################################################################################################################################
def run(*args, data=b''):
    return subprocess.run(args, input=data, capture_output=True, check=True, timeout=160).stdout


######################################################################################################################################################
# containers 関数
# namespaceとコンテナ名を両方照合する。
######################################################################################################################################################
def containers(group):
    items = json.loads(run('crictl', 'ps', '-o', 'json'))['containers']
    return [obj['id'] for obj in items if (obj['labels'].get('io.kubernetes.pod.namespace'), obj['metadata']['name']) in GROUPS[group]]


######################################################################################################################################################
# stop 関数
# ゲームは保存後に終了し、DBは通常のshutdownを待つ。
######################################################################################################################################################
def stop(group, identifier):
    prefix = ['crictl', 'exec', identifier]
    if group == 'game':
        run(*prefix, 'rcon-cli', 'save-on')
        run(*prefix, 'rcon-cli', 'save-all', 'flush')
        run(*prefix, 'rcon-cli', 'stop')
    elif group == 'database':
        run(*prefix, 'sh', '-ec', 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mariadb-admin --user=root shutdown')
    else:
        pid = int(json.loads(run('crictl', 'inspect', identifier))['info']['pid'])
        if pid <= 1:
            raise ValueError()
        fd = os.pidfd_open(pid)
        try:
            if identifier not in Path('/proc', str(pid), 'cgroup').read_text():
                raise ValueError()
            signal.pidfd_send_signal(fd, signal.SIGTERM)
        finally:
            os.close(fd)
    for _ in range(90):
        status = json.loads(run('crictl', 'inspect', identifier))['status']
        if status['state'] == 'CONTAINER_EXITED':
            if status['exitCode'] not in ((0, 143) if group == 'close' else (0,)):
                raise ValueError()
            return
        time.sleep(2)
    raise TimeoutError()


######################################################################################################################################################
# drain 関数
# CephFSを接続したまま再起動を抑え、停止結果を確認する。
######################################################################################################################################################
def drain(number, group):
    if run('hostname', '-s').decode().strip() != 'ubuntu-' + number:
        raise ValueError()
    if group == 'block':
        run('nft', '-f', '-', data=RULES)
        Path('/etc/linux-node-guard/production.json').unlink(missing_ok=True)
        run('systemctl', 'stop', 'kubelet.service')
    if run('systemctl', 'show', '-p', 'ActiveState', '--value', 'kubelet.service').strip() != b'inactive':
        raise ValueError()
    if group == 'block':
        return
    for identifier in containers(group):
        stop(group, identifier)
    if containers(group):
        raise ValueError()
    if group == 'database':
        if any(containers(name) for name in GROUPS):
            raise ValueError()
        run('sync')


if __name__ == '__main__':
    try:
        drain(*sys.argv[1:])
    except (TimeoutError, subprocess.TimeoutExpired):
        raise SystemExit(20) from None
    except subprocess.CalledProcessError:
        raise SystemExit(21) from None
    except ValueError:
        raise SystemExit(22) from None
    except Exception:
        raise SystemExit(1) from None
