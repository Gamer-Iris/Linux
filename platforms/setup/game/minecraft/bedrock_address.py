######################################################################################################################################################
# ファイル   : bedrock_address.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Maintain explicit LAN and WAN candidates for Geyser's NetherNet listener."""
from pathlib import Path
import sys
import getpass
import ipaddress
import json
import time
import urllib.request

# 直接実行でもsetupの共通部品を読み込めるよう、基点をそろえる。
sys.path.insert(0, str(next(parent for parent in Path(__file__).resolve().parents if (parent / 'setup.sh').is_file() and (parent / 'site.yml').is_file())))

from core.automation_runtime import NoRedirect; from core.automation_runtime import configure_diagnostics; from core.automation_runtime import load_settings; from core.automation_runtime import private_write; from core.automation_runtime import privileged; from core.automation_runtime import require_controller
from apps import SETTINGS, ROOT, verify_cluster
from security.ssh_keys import SetupError






CONFIG = 'minecraft-proxy/plugins/Geyser-BungeeCord/config.yml'


######################################################################################################################################################
# addresses 関数
# LANと公開側のIPv4を検証し、NetherNetで通知する接続候補を作る。
# @param settings : 検証済み設定。public_ipv4がautoなら外部のIPv4応答を使う
# @return 値                  : ポート19132付きのLAN・WAN候補
# @error 応答が不正、過大、または公開用IPv4でない場合。
######################################################################################################################################################
def addresses(settings):
    lan = ipaddress.IPv4Address(settings['network']['service_ips']['minecraft_proxy'])
    configured = settings['applications']['minecraft'].get('public_ipv4', 'auto')
    if configured == 'auto':
        # IPv4を直接指定し、デュアルスタックのホストでもIPv4を取得する。
        request = urllib.request.Request('https://1.1.1.1/cdn-cgi/trace', headers={'User-Agent': 'Linux-production-readiness/1.0'})
        with urllib.request.build_opener(NoRedirect()).open(request, timeout=20) as response:
            if response.status != 200:
                raise SetupError('外部IPv4の確認が失敗しました')
            lines = response.read(8193)
        if len(lines) > 8192:
            raise SetupError('外部IPv4の応答が想定サイズを超えました')
        found = [line[3:] for line in lines.decode('ascii').splitlines() if line.startswith('ip=')]
        if len(found) != 1:
            raise SetupError('外部IPv4の応答を確認できません')
        configured = found[0]
    wan = ipaddress.IPv4Address(configured)
    if not wan.is_global or lan == wan:
        raise SetupError('Bedrockの公開側IPv4を確認できません')
    return [str(lan) + ':19132', str(wan) + ':19132']


######################################################################################################################################################
# configure 関数
# 固定版のGeyser設定を更新し、適用した接続候補を記録する。
# @param  settings           : 検証済み設定
# @param  candidates         : 取得済みの候補。省略時は公開側のIPv4も取得する
# @return なし
######################################################################################################################################################
def configure(settings, candidates=None):
    from game.minecraft.minecraft_initial import update_yaml
    candidates = addresses(settings) if candidates is None else candidates

    ##################################################################################################################################################
    # modify 関数
    # 既知の設定書式を確認してから、FloodgateとNetherNetの待受けを設定する。
    # @param  value              : 読み込んだGeyserの設定辞書
    # @return なし
    # @note   辞書を更新する。
    ##################################################################################################################################################
    def modify(value):
        if 'java' not in value or 'bedrock' not in value or not isinstance(value.get('config-version'), int):
            raise SetupError('Geyserの固定版設定の書式を確認できません')
        value['java']['auth-type'] = 'floodgate'
        value['bedrock'].update(address='0.0.0.0', port=19132, transport='nethernet')
        value['bedrock']['clone-remote-port'] = False
        value['bedrock']['webrtc-port'] = 19132
        value['bedrock'].setdefault('signaling', {}).update({'mode': 'builtin', 'advertise-addresses': candidates, 'stun-discovery': False})
    update_yaml(CONFIG, modify)
    private_write(Path.home() / '.local/state/linux-setup/bedrock-address.json', json.dumps(candidates))


######################################################################################################################################################
# refresh 関数
# 候補が変わった場合または前回中断した場合だけ、Minecraftを停止して設定し直す。
# @param  settings           : 検証済み設定
# @param  state              : 初期設定と保守の記録先
# @return なし
# @note   変更不要なら接続設定に触れず戻る。
# @error 初期設定が未完了、PVC照合や起動後の検査に失敗した場合。
######################################################################################################################################################
def refresh(settings, state):
    from game.minecraft import minecraft_initial as mc
    if not (state / 'minecraft/complete').exists():
        raise SetupError('Minecraftの初期設定が完了していません')
    automatic = settings['applications']['minecraft'].get('public_ipv4', 'auto') == 'auto'
    try:
        candidates = addresses(settings)
    except (SetupError, OSError, ValueError):
        if automatic:
            path = state / 'bedrock-address-scheduled.json'
            status = json.loads(path.read_text()) if path.is_file() else {}
            status['last_failed'] = time.time()
            status.setdefault('failed_since', status['last_failed'])
            private_write(path, json.dumps(status))
        raise
    if automatic:
        from maintenance.schedules import completed
        completed(state, 'bedrock-address')
    current = state / 'bedrock-address.json'
    work = state / 'bedrock-refresh'
    pending = work / 'pending.json'
    if not pending.exists() and current.exists() and json.loads(current.read_text()) == candidates:
        return
    # 設定の書込み後に失敗しても、最初の記録を再試行時まで残す。
    work.mkdir(parents=True, exist_ok=True, mode=0o700)
    private_write(pending, json.dumps(candidates))
    mc.verify_volumes(state / 'minecraft')
    previous = mc.acquire(settings, work)
    try:
        mc.stop()
        mc.maintenance_pod()
        old = work / 'before-geyser.yml'
        if not old.exists():
            private_write(old, mc.read_file(CONFIG))
        configure(settings, candidates)
        mc.start()
        mc.verify_runtime()
        mc.restore_scheduling(previous)
        mc.kubectl('-n', 'minecraft', 'delete', 'configmap', mc.LOCK, '--wait=true')
        pending.unlink()
        (work / 'scheduling.json').unlink()
        old.unlink()
    except Exception:
        mc.patch_resource('application', 'minecraft', 'argocd', {'spec': {'syncPolicy': {'automated': None}}})
        mc.stop()
        raise


######################################################################################################################################################
# install_timer 関数
# 一般ユーザーで公開側のIPv4を定期確認するtimerを登録する。
# @param  settings           : sudo実行に使用する設定
# @return なし
# @error systemdの書式を壊すパス、登録や起動の失敗。
######################################################################################################################################################
def install_timer(settings):
    home = Path.home()
    script = ROOT / 'platforms/setup/setup.sh'
    if any(char in str(script) + str(home) for char in '\r\n"%'):
        raise SetupError('Bedrock更新serviceのパスが不正です')
    service = f'''[Unit]
Description=Refresh Bedrock LAN and WAN addresses
Wants=network-online.target
After=network-online.target
ConditionPathExists={home}/.local/state/linux-setup/minecraft/complete
[Service]
Type=oneshot
User={getpass.getuser()}
Environment="HOME={home}"
Environment="PATH={home}/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
ExecStart=/bin/bash "{script}" refresh-bedrock
UMask=0077
TimeoutStartSec=3600
'''
    timer = '''[Unit]
Description=Check Bedrock public address every five minutes
[Timer]
OnBootSec=5min
OnUnitInactiveSec=5min
[Install]
WantedBy=timers.target
'''
    for suffix, value in [('service', service), ('timer', timer)]:
        privileged(settings, ['install', '-m', '0644', '/dev/stdin', '/etc/systemd/system/linux-bedrock-address.' + suffix], data=value.encode())
    privileged(settings, ['systemctl', 'daemon-reload'])
    privileged(settings, ['systemctl', 'enable', '--now', 'linux-bedrock-address.timer'])


######################################################################################################################################################
# main 関数
# 運用ロックの待ち合わせと中断回復を行い、このクラスタの接続候補を更新する。
# @return なし
# @note   240秒待ってもロックが取れない回は理由を保存して省く。
######################################################################################################################################################
def main():
    import fcntl
    settings = load_settings(SETTINGS)
    require_controller(settings)
    state = Path.home() / '.local/state/linux-setup'
    configure_diagnostics(settings, state / 'logs')
    with (state / 'running.lock').open('a') as lock:
        from core.operation_lock import acquire
        try:
            acquire(lock, scheduled=True, timeout=240)
        except SetupError:
            print('別の運用処理が継続中のため、Bedrockの確認は次の回へ送ります', flush=True)
            return
        if (state / 'backup-pending.json').exists():
            from backup.backup_operations import recover_backup
            from backup.backup_store import unmount_store
            try:
                recover_backup(settings, state)
            finally:
                unmount_store(settings)
        from core.automation_runtime import require_no_maintenance
        require_no_maintenance(state)
        verify_cluster(settings, state)
        refresh(settings, state)


if __name__ == '__main__':
    try:
        main()
    except SetupError as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1)
    except (OSError, ValueError, KeyError):
        print('Bedrock接続先の更新を停止しました。秘密を含む詳細は表示しません', file=sys.stderr)
        raise SystemExit(1)
