######################################################################################################################################################
# ファイル   : publication_guard.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""worker自身で時限公開を閉じる。Kubernetes APIや制御機の稼働に依存しない。"""
import json
import os
from pathlib import Path
import re
import socket
import subprocess
import sys
import time
import urllib.request

FOLDER = Path('/var/lib/linux-publication-test')
TABLE = 'linux_publication_test'


######################################################################################################################################################
# run 関数
# 外部処理の応答や認証をログへ出さず、失敗だけを通知する。
######################################################################################################################################################
def run(args, data=None, timeout=120, accepted=(0,)):
    result = subprocess.run(args, input=data, capture_output=True, timeout=timeout)
    if result.returncode not in accepted:
        raise RuntimeError('publication guard command failed')
    return result


######################################################################################################################################################
# load 関数
# 所有者と対象workerを確認してから公開期限を読む。
######################################################################################################################################################
def load():
    path = FOLDER / 'record.json'
    if path.is_symlink() or path.stat().st_uid != 0 or path.stat().st_mode & 0o077:
        raise RuntimeError('publication guard record ownership')
    record = json.loads(path.read_text())
    if (
        record['worker'] not in ('ubuntu-201', 'ubuntu-301') or socket.gethostname().split('.')[0] != record['worker']
        or not re.fullmatch('[a-f0-9]{32}', record['run']) or type(record['deadline']) is not int
    ):
        raise RuntimeError('publication guard identity')
    return record


######################################################################################################################################################
# rules 関数
# 予約時に常設のゲーム遮断を複製し、Tunnelの遮断と一緒に保存する。
######################################################################################################################################################
def rules():
    source = Path('/etc/linux-node-guard/rules.nft').read_text()
    head, separator, _ = source.partition(' chain output {')
    prefix = 'table inet linux_node_guard {'
    if not separator or not head.startswith(prefix) or 'set game_open {' not in head or 'elements' in head:
        raise RuntimeError('game block unavailable')
    return f'''table inet {TABLE} {{{head[len(prefix):]}
    chain incoming {{
        type filter hook prerouting priority -310; policy accept;
        tcp dport 7844 drop
        udp dport 7844 drop
    }}
    chain outgoing {{
        type filter hook output priority -310; policy accept;
        tcp dport 7844 drop
        udp dport 7844 drop
    }}
}}
'''


######################################################################################################################################################
# verify_block 関数
# 再起動時と期限後は常設の許可が空で、遮断が稼働していることを確認する。
######################################################################################################################################################
def verify_block():
    source = Path('/etc/linux-node-guard/runtime.py')
    import runpy
    runpy.run_path(str(source))['check_game']()
    actual = run(['nft', '-s', '-t', 'list', 'table', 'inet', 'linux_node_guard']).stdout
    if not actual or actual != (source.parent / 'active.nft').read_bytes():
        raise RuntimeError('node boundary changed')
    temporary = run(['nft', 'list', 'table', 'inet', TABLE]).stdout.decode()
    if not all(expr in temporary for expr in ('set game_open', 'chain game_before', 'chain game_after', 'chain game_reply')):
        raise RuntimeError('game block missing')
    if any(temporary.count(expr) != 2 for expr in ('tcp dport 7844 drop', 'udp dport 7844 drop')):
        raise RuntimeError('tunnel block missing')


######################################################################################################################################################
# block 関数
# ゲームの公開許可を消し、制御機やAPIが停止中でもTunnelを閉じる。
######################################################################################################################################################
def block(record):
    try:
        run(['nft', 'flush', 'set', 'inet', 'linux_node_guard', 'game_open'])
    finally:
        block_reserved(record)


######################################################################################################################################################
# block_reserved 関数
# 常設の許可を消せない場合も予約時のルールでゲームとTunnelを遮断する。
######################################################################################################################################################
def block_reserved(record):
    existing = run(['nft', 'list', 'table', 'inet', TABLE], accepted=(0, 1))
    saved = (FOLDER / 'block.nft').read_text()
    marker = FOLDER / 'blocked'
    if existing.returncode == 0:
        if not marker.exists() or marker.read_text() != record['run']:
            raise RuntimeError('publication guard foreign firewall')
        run(['nft', '--check', '-f', '-'], ('delete table inet ' + TABLE + '\n' + saved).encode())
        run(['nft', '-f', '-'], ('delete table inet ' + TABLE + '\n' + saved).encode())
    else:
        marker.write_text(record['run'])
        os.chmod(marker, 0o600)
        run(['nft', '-f', '-'], saved.encode())


######################################################################################################################################################
# notify 関数
# 制御機を通さず、閉鎖失敗の固定文だけをDiscordへ送る。
######################################################################################################################################################
def notify():
    path = FOLDER / 'notice.json'
    url = json.loads(path.read_text()).get('url', '')
    if not url:
        return
    if not re.fullmatch(r'https://(?:discord.com|discordapp.com)/api/webhooks/[^\s]+', url):
        raise RuntimeError('publication guard notification address')
    request = urllib.request.Request(url, data=json.dumps({'content': '時限公開の閉鎖を確認できません。workerの保護設定を残しました。通信遮断の状態を確認し、unpublishで復旧してください。'}).encode(), headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(request, timeout=20) as response:
        if response.status not in (200, 204):
            raise RuntimeError('publication guard notification failed')
    return True


######################################################################################################################################################
# tick 関数
# 再起動時は期限前でも閉じ、それ以外は期限後の閉鎖を繰り返す。
######################################################################################################################################################
def tick(boot=False):
    record = load()
    pending = FOLDER / 'notice-pending'
    sent = FOLDER / 'notice-sent'
    if not boot and time.time() < record['deadline'] and not (FOLDER / 'blocked').exists() and not pending.exists():
        return
    try:
        block(record)
        verify_block()
    except Exception:
        (FOLDER / 'closure-failed').touch(mode=0o600)
        if not sent.exists() or time.time() - sent.stat().st_mtime >= 300:
            pending.touch(mode=0o600)
        raise
    finally:
        if pending.exists():
            try:
                if notify():
                    sent.touch(mode=0o600)
                pending.unlink()
            except Exception:
                print('時限公開の遮断失敗を次回もう一度通知します。', file=sys.stderr)


if __name__ == '__main__':
    try:
        tick(boot=sys.argv[1:] == ['boot'])
    except Exception:
        print('時限公開の閉鎖を確認できません。保護設定を残します。', file=sys.stderr)
        raise SystemExit(1)
