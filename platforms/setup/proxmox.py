######################################################################################################################################################
# ファイル   : proxmox.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Build the servers from pve-01: SSH keys, common settings, cluster, Ceph and the Kubernetes VMs. Safe to run again."""
import argparse
import hashlib
import ipaddress
import json
import os
from pathlib import Path
import re
import shlex
import socket
import subprocess
import sys
import time

import yaml
from core.automation_runtime import private_write
from security.ssh_keys import PLACEHOLDER; from security.ssh_keys import STATE_DIR; from security.ssh_keys import Connection; from security.ssh_keys import SetupError; from security.ssh_keys import confirm_key_deletions; from security.ssh_keys import hand_over; from security.ssh_keys import load_hosts; from security.ssh_keys import run as replace_all_keys; from security.ssh_keys import with_values
from maintenance.sync_repository import SYNC as REPOSITORY_SYNC

ROOT = Path(__file__).resolve().parents[2]





GUEST_AGENT = r"""
set -eu
test "$(hostname -s)" = "$VM_NAME" || exit 21
if ! systemctl is-active --quiet qemu-guest-agent; then
    if ! command -v qemu-ga >/dev/null; then
        sudo -n apt-get -o DPkg::Lock::Timeout=600 update -q
        sudo -n env DEBIAN_FRONTEND=noninteractive apt-get -o DPkg::Lock::Timeout=600 install -y -q qemu-guest-agent
    fi
    sudo -n systemctl start qemu-guest-agent
fi
"""
GUEST_KEY = r"""
for attempt in {1..30}; do
    if qm guest cmd "$VMID" ping >/dev/null 2>&1; then
        qm guest exec "$VMID" --timeout 30 -- /bin/cat /etc/ssh/ssh_host_ed25519_key.pub
        exit
    fi
    sleep 2
done
exit 21
"""


######################################################################################################################################################
# verify_guest_key 関数
# 初回SSHで記録した鍵を、物理機経由で取得したゲストの公開鍵と照合する。
######################################################################################################################################################
def verify_guest_key(known_hosts, address, response):
    import base64
    import hashlib
    reply = json.loads(response)
    keys = [line.split()[1:3] for line in known_hosts.read_text(encoding='utf8').splitlines() if line.startswith(address + ' ')]
    expected = reply.get('out-data', '').split()[:2]
    if reply.get('exited') != 1 or reply.get('exitcode') != 0 or reply.get('out-truncated') or len(expected) != 2 or expected[0] != 'ssh-ed25519' or len(keys) != 1 or keys[0][0:1] != ['ssh-ed25519']:
        raise SetupError('VMの初回ホスト鍵を一意に確認できません')

    ##################################################################################################################################################
    # fingerprint 関数
    # OpenSSHの公開鍵本体だけを比較する。
    ##################################################################################################################################################
    def fingerprint(key):
        raw = base64.b64decode(key[1], validate=True)
        if len(raw) != 51 or not raw.startswith(b'\x00\x00\x00\x0bssh-ed25519\x00\x00\x00\x20'):
            raise SetupError('VMのホスト鍵形式が不正です')
        return hashlib.sha256(raw).digest()
    if fingerprint(expected) != fingerprint(keys[0]):
        raise SetupError('VMの初回ホスト鍵がguest agentと一致しません')


UBUNTU_KEY = 'D2EB44626FDDC30B513D5BB71A5D6C4C7DB87C81'
DISK_CHECK = 'python3 - "$DISK" "$SERIAL" <<\'DISK_CHECK_PY\'\n' + (ROOT / 'platforms/setup/bootstrap/proxmox_checks.py').read_text(encoding='utf-8') + '\nDISK_CHECK_PY\n'

BASE = r"""
timedatectl set-timezone Asia/Tokyo
swapoff -a
sed -i '/^[^#].*\sswap\s/s/^/#/' /etc/fstab
if systemctl list-unit-files swapfile.swap 2>/dev/null | match '^swapfile.swap'; then
    systemctl disable --now swapfile.swap || true
    systemctl mask swapfile.swap
fi
update_packages
apt-get install -y -q git ufw nftables curl jq netcat-openbsd wget less python3 python3-yaml python3-requests $EXTRA_PACKAGES
test -z "$(swapon --show --noheadings)"
"""

# 変更前の状態へ10分後に戻す予約を入れる。予約は接続と保護対象の到達を確認した後に取り消す。
FIREWALL = r"""
if command -v pve-firewall >/dev/null; then pve-firewall status | match disabled; fi
allow() { ufw allow proto "$1" from "$LAN" to any port "$2" >/dev/null; }
install -d -m 700 /var/lib/linux-setup
backup=/var/lib/linux-setup/ufw-before
if [ -e "$backup" ]; then echo 'NG 前回のufw変更が未確定です。コンソールで復旧してから再実行してください'; exit 21; fi
systemctl stop ufw-rollback.timer 2>/dev/null || true
systemctl reset-failed ufw-rollback.service 2>/dev/null || true
mkdir -m 700 "$backup"
cp -a /etc/ufw "$backup/ufw"
cp -a /etc/default/ufw "$backup/default"
if ufw status | match '^Status: active'; then echo active > "$backup/state"; else echo inactive > "$backup/state"; fi
cat > /var/lib/linux-setup/restore-ufw.sh <<'RESTORE'
#!/bin/bash
set -euo pipefail
backup=/var/lib/linux-setup/ufw-before
test -f "$backup/state"
cp -a "$backup/ufw/." /etc/ufw/
cp -a "$backup/default" /etc/default/ufw
if [ "$(cat "$backup/state")" = active ]; then ufw --force enable; ufw reload; else ufw disable; fi
mv "$backup" "/var/lib/linux-setup/ufw-restored-$(date +%Y%m%d%H%M%S)"
RESTORE
chmod 700 /var/lib/linux-setup/restore-ufw.sh
systemd-run --unit=ufw-rollback --on-active=600 /bin/bash /var/lib/linux-setup/restore-ufw.sh
sed -i 's/^IPV6=.*/IPV6=yes/' /etc/default/ufw
grep -qx 'IPV6=yes' /etc/default/ufw
ufw default deny incoming >/dev/null
management_allow() {
    local port="$1"
    if [ -n "${MANAGEMENT:-}" ]; then
        ufw delete allow proto tcp from "$LAN" to any port "$port" >/dev/null 2>&1 || true
        ufw delete allow in on tailscale0 to any port "$port" proto tcp >/dev/null 2>&1 || true
        while read -r source; do
            [ -z "$source" ] || ufw allow proto tcp from "$source" to any port "$port" >/dev/null
        done <<< "$MANAGEMENT"
    else
        allow tcp "$port"
    fi
}
management_allow 22
case "$ROLE" in
    physical|cluster|other)
        if [ -z "${MANAGEMENT:-}" ]; then ufw allow in on tailscale0 to any port 22 proto tcp >/dev/null; fi ;;
esac
case "$ROLE" in
    physical|cluster)
        old_web() {
            local added
            added=$(ufw show added) || return 1
            python3 - "${WEB_LEGACY:-}" "$added" <<'PY'
import ipaddress, shlex, sys
for line in sys.argv[2].splitlines():
    if not line.startswith('ufw allow '):
        continue
    fields = shlex.split(line)
    owned = fields[-2:] == ['comment', 'linux-setup-worker-8006']
    if owned:
        fields = fields[:-2]
    if 'from' not in fields:
        if owned:
            raise ValueError('workerの許可元がありません')
        continue
    source = fields[fields.index('from') + 1]
    if not owned and source.removesuffix('/32') not in sys.argv[1].split():
        continue
    rule = ['from', source, 'to', 'any', 'port', '8006']
    if fields[2:] in (rule + ['proto', 'tcp'], ['proto', 'tcp'] + rule):
        address = str(ipaddress.IPv4Address(source.removesuffix('/32')))
        sys.stdout.buffer.write((address + '\n').encode('ascii'))
    elif owned:
        raise ValueError('workerの管理用許可の形式を確認してください')
PY
        }
        previous=$(old_web) || exit 21
        if [ -n "$previous" ]; then
            while read -r worker; do
                ufw delete allow proto tcp from "$worker" to any port 8006 >/dev/null || exit 21
            done <<< "$previous"
            remaining=$(old_web) || exit 21
            test -z "$remaining" || exit 21
        fi
        management_allow 8006
        if [ -n "${MANAGEMENT:-}" ]; then
            while read -r worker; do
                [ -z "$worker" ] || ufw allow proto tcp from "$worker" to any port 8006 comment linux-setup-worker-8006 >/dev/null
            done <<< "${WEB_SOURCES:-}"
        fi
        if [ -z "${MANAGEMENT:-}" ]; then ufw allow in on tailscale0 to any port 8006 proto tcp >/dev/null; fi ;;
esac
case "$ROLE" in
    cluster)
        allow udp 5405:5412; allow tcp 3300; allow tcp 6789; allow tcp 6800:7568; allow tcp 60000:60050 ;;
    control-plane|worker)
        allow udp 4789; allow tcp 7946; allow udp 7946; allow tcp 9100; allow tcp 10250 ;;
esac
if [ "$ROLE" = control-plane ]; then allow tcp 6443; fi
while read -r protocol port; do
    [ -z "$protocol" ] || allow "$protocol" "$port"
done <<< "$EXTRA_ALLOWED"
while read -r protocol port; do
    [ -z "$protocol" ] || ufw insert 1 deny proto "$protocol" from any to any port "$port" >/dev/null
done <<< "$EXTRA_CLOSED"
if [ "$ROLE" != other ]; then
    sed -i 's/^DEFAULT_FORWARD_POLICY=.*/DEFAULT_FORWARD_POLICY="ACCEPT"/' /etc/default/ufw
fi
# 送信元を限定した許可に置き換えたportだけ、以前の無制限の許可を消す
for rule in 22 22/tcp OpenSSH 8006 8006/tcp; do ufw delete allow "$rule" >/dev/null 2>&1 || true; done
ufw --force enable
ufw reload
"""

FIREWALL_KEEP = r"""
ufw status | match '^Status: active'
if ufw status | grep ALLOW | grep Anywhere | grep -v tailscale0 >/dev/null; then
    echo 'NG 送信元を制限していない既存のufwルールが残っています'; exit 21
fi
systemctl stop ufw-rollback.timer
mv /var/lib/linux-setup/ufw-before "/var/lib/linux-setup/ufw-confirmed-$(date +%Y%m%d%H%M%S)"
"""

CEPH_REBOOT_CHECK = r"""
if [ -e /etc/pve/ceph.conf ]; then
    for _ in $(seq 120); do
        if [ "$(ceph health)" = HEALTH_OK ]; then exit 0; fi
        sleep 5
    done
    echo 'NG 再起動後にCephが正常へ戻りません'; exit 21
fi
"""

PROTECTED_REACHABLE = r"""
python3 - "$PROTECTED" <<'PY'
import json,socket,sys
for host in json.loads(sys.argv[1]):
    with socket.create_connection((host['ip'], host['probe_port']),timeout=5):
        pass
PY
"""


######################################################################################################################################################
# unapproved_listeners 関数
# 既存の待ち受けを役割と利用者の許可・閉鎖指定に照合し、未確認portを列挙する。
# @param  text               : ssの結果
# @param  role               : ホストの役割
# @param  allowed            : 許可するprotocolとport
# @param  closed             : 閉鎖するprotocolとport
# @return 値                  : 未確認のportとプログラム名の整列済み一覧
######################################################################################################################################################
def unapproved_listeners(text, role, allowed, closed):
    base = {('tcp', 22)}
    if role == 'physical':
        base.add(('tcp', 8006))
    accepted = base | set(allowed) | set(closed)
    pending = []
    for line in text.splitlines():
        fields = line.split()
        if len(fields) < 6 or fields[0] not in ('tcp', 'udp'):
            raise SetupError('待ち受けportの応答形式が正しくありません')
        address, separator, port = fields[4].rpartition(':')
        if not separator or not port.isdigit():
            raise SetupError('待ち受けportの応答形式が正しくありません')
        address = address.strip('[]')
        if address == '::1' or address.startswith('127.'):
            continue
        programs = re.findall(r'\("([A-Za-z0-9_.+-]+)"', line)
        # tailscaledはUDPの動的な全アドレス待受けと専用ネットワーク上のTCPを使う。
        # 他のプログラムやLANのTCPは除外しない。
        try:
            ip = ipaddress.ip_address(address.split('%')[0])
            overlay = ip in ipaddress.ip_network('100.64.0.0/10') if ip.version == 4 else ip in ipaddress.ip_network('fd7a:115c:a1e0::/48')
        except ValueError:
            overlay = False
        if programs == ['tailscaled'] and (overlay or (fields[0] == 'udp' and address in ('*', '0.0.0.0', '::'))):
            continue
        if (fields[0], int(port)) not in accepted:
            pending.append(f'{fields[0]}/{int(port)} ({",".join(programs) or "unknown"})')
    return sorted(set(pending))


######################################################################################################################################################
# cloud_init_ready 関数
# cloud-init終了0を成功とし、終了2はdoneかつ全階層のerrorsが空の場合だけ完了扱いにする。
# @param  code               : 終了コード
# @param  text               : JSON状態
# @return 値                  : 完了ならTrue。未完了や障害はSetupError
######################################################################################################################################################
def cloud_init_ready(code, text):
    if code == 0:
        return True
    if code == 2:
        data = json.loads(text)

        ##############################################################################################################################################
        # errors 関数
        # cloud-initの入れ子になった全errors項目に、実際のエラーが残るか調べる。
        # @param  value              : JSONの部分構造
        # @return 値                  : 1つでもerrorsが空でなければTrue
        ##############################################################################################################################################
        def errors(value):
            if isinstance(value, dict):
                return any(bool(item) if key == 'errors' else errors(item) for key, item in value.items())
            if isinstance(value, list):
                return any(errors(item) for item in value)
            return False
        if data.get('status') == 'done' and 'errors' in data and not errors(data):
            return True
    raise SetupError('cloud-initの初期化が完了していません。VMコンソールでcloud-init status --longを確認してください')


######################################################################################################################################################
# settings_check 関数
# 削除直前の照合だけに使うsaltと検証値をSSHの標準入力へ渡す。
######################################################################################################################################################
def settings_check(content, *, original=False):
    salt = os.urandom(16)
    parameters = dict(n=32768, r=8, p=3, maxmem=67108864)
    expected = hashlib.scrypt(content, salt=salt, **parameters)
    path = '"$original"' if original else '"$HOME/Linux/platforms/settings/settings_secret.yml"'
    return f"""python3 - {path} <<'CHECK_SETTINGS'
import hashlib, hmac, os, stat, sys
with os.fdopen(os.open(sys.argv[1], os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0)), 'rb') as source:
    if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
        sys.exit(1)
    actual = hashlib.scrypt(source.read(), salt={salt!r}, **{parameters!r})
sys.exit(0 if hmac.compare_digest(actual, {expected!r}) else 1)
CHECK_SETTINGS
"""


######################################################################################################################################################
# without_root_passwords 関数
# YAMLの位置情報を使い、コメントを残して物理機のroot認証情報だけを取り除く。
######################################################################################################################################################
def without_root_passwords(text):
    document = yaml.compose(text)

    ##################################################################################################################################################
    # field 関数
    # YAML辞書ノードから指定した項目の値ノードを得る。
    # @param  node               : 対象辞書ノード
    # @param  name               : 項目名
    # @return 値                  : 値ノード。必須項目の不在は例外
    ##################################################################################################################################################
    def field(node, name):
        return next(value for key, value in node.value if key.value == name)
    edits = []
    for host in field(field(document, 'nodes'), 'proxmox').value:
        for key, value in host.value:
            if key.value != 'root_password':
                continue
            start, end = key.start_mark.index, value.end_mark.index
            line = text.rfind('\n', 0, start) + 1
            if not text[line:start].strip():
                start = line
                end = text.find('\n', end) + 1 or len(text)
            else:
                cursor = end
                while cursor < len(text) and text[cursor] in ' \t':
                    cursor += 1
                if text[cursor:cursor + 1] == ',':
                    end = cursor + 1
                else:
                    cursor = start - 1
                    while text[cursor] in ' \t':
                        cursor -= 1
                    if text[cursor] == ',':
                        start = cursor
            edits.append((start, end))
    for start, end in sorted(edits, reverse=True):
        text = text[:start] + text[end:]
    for host in yaml.safe_load(text)['nodes']['proxmox']:
        if 'root_password' in host:
            raise SetupError('root_passwordの除去に失敗しました')
    return text

TAILSCALE = r"""
if ! command -v tailscale >/dev/null; then
    . /etc/os-release
    url="https://pkgs.tailscale.com/stable/${ID}/${VERSION_CODENAME}"
    curl -fsSL "${url}.noarmor.gpg" -o /usr/share/keyrings/tailscale-archive-keyring.gpg
    curl -fsSL "${url}.tailscale-keyring.list" -o /etc/apt/sources.list.d/tailscale.list
    update_packages
    apt-get install -y -q tailscale
fi
systemctl enable --now tailscaled
if [ "$(tailscale status --json 2>/dev/null | jq -r .BackendState)" != Running ]; then
    if [ -z "$AUTH_KEY" ]; then echo 'NEED tailscale.auth_key'; exit 20; fi
    key="$(mktemp)"
    trap 'rm -f "$key"' EXIT
    printf '%s' "$AUTH_KEY" > "$key"
    tailscale up --accept-dns=false --auth-key "file:$key"
fi
# 接続済みでも期限付きの鍵なら、無人運用へ進めない。
tailscale status --json | jq -e '
    .BackendState == "Running" and
    (.Self.Tags | type == "array" and length > 0) and
    (.Self.Expired != true) and
    (.Self.KeyExpiry == null or .Self.KeyExpiry == "0001-01-01T00:00:00Z")
' >/dev/null || { echo 'Tailscaleのタグまたは端末鍵の期限を確認できません'; exit 21; }
tailscale ip -4
"""

# 既存資材とリポジトリ再作成時に同じ記録付きの認証移行処理を使う。
CLONE = r"""set -euo pipefail
if [ ! -e "$HOME/Linux" ]; then
    git -c credential.helper= clone -q --branch main --single-branch -- "$URL" "$HOME/Linux"
    test "$(git -C "$HOME/Linux" rev-parse HEAD)" = "$COMMIT"
    exit 0
fi
NODE=$(hostname -s)
""" + REPOSITORY_SYNC

SETTINGS = r"""
set -eu
umask 077
path="$HOME/Linux/platforms/settings/settings_secret.yml"
test ! -L "$path"
test ! -L "$path.new"
temporary=$(mktemp "$path.XXXXXXXX")
trap 'rm -f -- "$temporary"' EXIT
printf '%s' "$SETTINGS_TEXT" > "$temporary"
mv -fT -- "$temporary" "$path"
trap - EXIT
"""
SETTINGS_SCOPED = 'test ! -e "$HOME/Linux/platforms/settings/settings_secret.yml.new" || exit 1\n' + SETTINGS

# 何も変更しない。クラスタとCephを作ってよい状態かだけを調べる
INSPECT = r"""
test "$(hostname)" = "$NODE" || { echo 'NG サーバー名が設定と違います'; exit 21; }
test "$(timedatectl show -p NTPSynchronized --value)" = yes || { echo 'NG 時刻が同期していません'; exit 21; }
getent hosts "$NODE" | awk '{print $1}' | match -xF "$IP" || { echo 'NG 自分の名前がLANのIPアドレスになりません'; exit 21; }
if [ -e /etc/pve/corosync.conf ]; then
    test -f /var/lib/linux-setup/cluster-owner && test "$(cat /var/lib/linux-setup/cluster-owner)" = "$OWNER" || { echo 'NG この構築が作ったクラスタではありません'; exit 21; }
    grep -qE "^[[:space:]]*cluster_name: $CLUSTER\$" /etc/pve/corosync.conf || { echo 'NG 別のクラスタに参加しています'; exit 21; }
    pvesh get /cluster/status --output-format json | jq -e '[.[] | select(.type == "node") | .name] - ["pve-01", "pve-02", "pve-03"] | length == 0' >/dev/null
elif [ -n "$(qm list | tail -n +2; pct list | tail -n +2)" ]; then
    echo 'NG クラスタに参加する前のサーバーにVMかCTがあります'; exit 21
fi
echo "VERSION $(pveversion | cut -d/ -f2)"
if [ -e /var/run/reboot-required ]; then echo REBOOT; fi
"""

CLUSTER_CREATE = r"""
if [ ! -e /etc/pve/corosync.conf ]; then
    install -d -m 700 /var/lib/linux-setup
    printf '%s\n' "$OWNER" > /var/lib/linux-setup/cluster-owner
    pvecm create "$CLUSTER"
fi
for _ in $(seq 60); do pvecm status 2>/dev/null | match -E '^Quorate: +Yes' && exit 0; sleep 2; done
exit 1
"""

ROOT_KEY = r"""
[ -f /root/.ssh/id_rsa ] || ssh-keygen -q -t rsa -b 4096 -N '' -f /root/.ssh/id_rsa
echo "PUBLIC $(cat /root/.ssh/id_rsa.pub)"
"""

ALLOW_ROOT_KEY = r"""
file=/root/.ssh/authorized_keys
touch "$file"
grep -qxF "$NODE_KEY" "$file" || printf '%s\n' "$NODE_KEY" >> "$file"
"""

# 参加先の接続先の記録を先に入れるため、確認の質問は出ない。
CLUSTER_JOIN = r"""
if [ ! -e /etc/pve/corosync.conf ]; then
    install -d -m 700 /var/lib/linux-setup
    printf '%s\n' "$OWNER" > /var/lib/linux-setup/cluster-owner
    printf '%s\n' "$KNOWN_HOST" >> /root/.ssh/known_hosts
    pvecm add "$FIRST_IP" --use_ssh 1 --link0 "$IP"
fi
for _ in $(seq 90); do
    if pvecm status 2>/dev/null | match -E '^Quorate: +Yes' && [ -d "/etc/pve/nodes/$FIRST_NODE" ]; then exit 0; fi
    sleep 2
done
exit 1
"""

CEPH_INSTALL = r"""
cat > /etc/apt/sources.list.d/ceph.sources <<'SOURCES'
Types: deb
URIs: https://download.proxmox.com/debian/ceph-squid
Suites: trixie
Components: no-subscription
Signed-By: /usr/share/keyrings/proxmox-archive-keyring.gpg
SOURCES
apt-get -o DPkg::Lock::Timeout=300 update -qq
for package in ceph ceph-mon ceph-mgr ceph-osd ceph-mds; do
    candidate=$(LC_ALL=C apt-cache policy "$package" | awk '/Candidate:/ {print $2}')
    case "$candidate" in 19.2.*) ;; *) echo 'NG Cephの候補がSquidではありません'; exit 21;; esac
    dpkg --compare-versions "$candidate" ge 19.2.6 || { echo 'NG Cephの候補が修正済みの版より古いです'; exit 21; }
done
installed=$(ceph --version 2>/dev/null | awk '{print $3}') || installed=0
if ! dpkg --compare-versions "${installed:-0}" ge 19.2.6 || ! command -v ceph-osd >/dev/null; then
    # pveceph installはaptの確認を省く指定を持たないため、設定ファイルで渡す
    conf="$(mktemp)"
    trap 'rm -f "$conf"' EXIT
    echo 'APT::Get::Assume-Yes "true";' > "$conf"
    APT_CONFIG="$conf" pveceph install --version squid --repository no-subscription
fi
ceph --version | match squid
for package in ceph ceph-mon ceph-mgr ceph-osd ceph-mds; do
    installed=$(dpkg-query -W -f='${Version}' "$package")
    case "$installed" in 19.2.*) ;; *) exit 21;; esac
    dpkg --compare-versions "$installed" ge 19.2.6 || { echo 'NG 導入したCephが修正済みの版より古いです'; exit 21; }
done
"""

CEPH_INIT = r"""
if [ -e /etc/pve/ceph.conf ]; then
    test -f /var/lib/linux-setup/ceph-owner && test "$(cat /var/lib/linux-setup/ceph-owner)" = "$OWNER" || exit 21
else
    printf '%s\n' "$OWNER" > /var/lib/linux-setup/ceph-owner
    pveceph init --network "$NETWORK" --size 3 --min_size 2
fi
fsid="$(ceph-conf --lookup fsid)"
test -n "$fsid"
if [ -f /var/lib/linux-setup/ceph-fsid ]; then
    test "$(cat /var/lib/linux-setup/ceph-fsid)" = "$fsid" || exit 21
else
    printf '%s\n' "$fsid" > /var/lib/linux-setup/ceph-fsid
fi
"""

CEPH_MON = r"""
has() { timeout 30 ceph node ls "$1" 2>/dev/null | jq -e --arg node "$NODE" '.[$node] | length > 0' >/dev/null; }
has mon || pveceph mon create
for _ in $(seq 60); do has mon && break; sleep 2; done
has mon
"""

CEPH_DAEMONS = CEPH_MON + r"""
has mgr || pveceph mgr create
"""

CEPH_KEYS = r"""
ceph health detail --format json | python3 -c 'import json,re,sys
checks=json.load(sys.stdin)["checks"]
if not isinstance(checks,dict): sys.exit(1)
bad=False
for code in ("AUTH_INSECURE_SERVICE_KEY_TYPE","AUTH_INSECURE_CLIENT_KEY_TYPE"):
    if code not in checks: continue
    bad=True
    details=checks[code].get("detail",[])
    for item in details:
        match=re.fullmatch(r"entity ((?:mon|mgr|osd|mds|client)\.[A-Za-z0-9_.-]{0,100}) using insecure key type: (aes|none|unknown)",item.get("message",""))
        if match: print("NG Ceph key="+match[1]+" type="+match[2])
        else: print("NG Ceph key=unknown type=unknown")
    if not details: print("NG Ceph key=unknown type=unknown")
sys.exit(1 if bad else 0)'
"""

CEPH_AUTH = CEPH_KEYS + r"""
ceph mon set auth_preferred_cipher aes256k
ceph mon set auth_service_cipher aes256k
ceph mon set auth_allowed_ciphers aes256k
"""

CEPH_VERIFY = CEPH_KEYS + r"""
ceph mon dump --format json | python3 -c 'import json,sys
value=json.load(sys.stdin)
assert value["auth_preferred_cipher"]["name"]=="aes256k"
assert value["auth_service_cipher"]["name"]=="aes256k"
assert [item["name"] for item in value["auth_allowed_ciphers"]]==["aes256k"]'
"""

CEPH_AUTH += CEPH_VERIFY

CEPH_OSD = 'disk_state="$(\n' + DISK_CHECK + ')"\n' + r"""
if [ "$disk_state" = blank ]; then
    pveceph osd create "$DISK"
elif [ "$disk_state" != owned ]; then
    exit 21
fi
if ! ceph node ls mds | jq -e --arg node "$NODE" '.[$node] | length > 0' >/dev/null; then pveceph mds create; fi
"""

CEPH_POOLS = r"""
for _ in $(seq 90); do [ "$(ceph osd stat -f json | jq .num_up_osds)" -ge "$COUNT" ] && break; sleep 2; done
ceph osd pool ls | match -xF "$RBD_POOL" || pveceph pool create "$RBD_POOL" --size 3 --min_size 2 --add_storages 1
ceph fs ls -f json | jq -e --arg name "$FS_NAME" 'any(.[]; .name == $name)' >/dev/null || pveceph fs create --name "$FS_NAME" --pg_num 32 --add-storage 0
for pool in "$RBD_POOL" "${FS_NAME}_data" "${FS_NAME}_metadata"; do
    ceph osd pool set "$pool" pg_autoscale_mode on
    test "$(ceph osd pool get "$pool" size -f json | jq .size)" = 3
    test "$(ceph osd pool get "$pool" min_size -f json | jq .min_size)" = 2
done
ceph osd pool ls | match -xF "$DATA_POOL"
pvesm status | awk '{print $1}' | match -xF "$RBD_POOL"
""" + CEPH_KEYS + r"""
for _ in $(seq 180); do
    if [ "$(ceph health)" = HEALTH_OK ] &&
        [ "$(ceph osd stat -f json | jq '[.num_up_osds, .num_in_osds] | min')" -ge "$COUNT" ] &&
        [ "$(ceph quorum_status -f json | jq '.quorum | length')" -eq "$COUNT" ] &&
        [ "$(ceph fs dump -f json 2>/dev/null | jq '.standbys | length')" -eq "$((COUNT - 1))" ]; then exit 0; fi
    sleep 5
done
ceph health detail
exit 1
"""

IMAGE = r"""
target="/var/lib/vz/template/iso/$FILE"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
cd "$work"
export GNUPGHOME="$work/gnupg"
mkdir -m 700 "$GNUPGHOME"
wget -q "$URL/SHA256SUMS" "$URL/SHA256SUMS.gpg"
wget -qO- "https://keyserver.ubuntu.com/pks/lookup?op=get&search=0x$SIGNER" | gpg -q --batch --import
gpg --batch --status-fd 1 --verify SHA256SUMS.gpg SHA256SUMS 2>/dev/null | match "^\[GNUPG:\] VALIDSIG .*$SIGNER"
expected="$(awk -v name="$FILE" '$2 == "*" name || $2 == name {print $1}' SHA256SUMS)"
test "${#expected}" -eq 64
if [ -f "$target" ] && [ "$(sha256sum < "$target" | cut -d' ' -f1)" = "$expected" ]; then exit 0; fi
wget -q "$URL/$FILE"
test "$(sha256sum < "$FILE" | cut -d' ' -f1)" = "$expected"
install -m 644 "$FILE" "$target"
"""

VM_CREATE = r"""
if compgen -G '/etc/pve/priv/linux-101-*' || compgen -G '/etc/pve/priv/linux-incident-*' || test -e /var/lib/linux-incident/blocked; then
    echo 'NG 復旧・隔離中です'
    exit 21
fi
if [ -e "/etc/pve/qemu-server/$VMID.conf" ]; then
    config="$(pvesh get "/nodes/$(hostname -s)/qemu/$VMID/config" --output-format json)"
    if ! printf '%s' "$config" | python3 -c '
import json,sys
c=json.load(sys.stdin)
owner,name,ip,gateway,pool=sys.argv[1:]
network=dict(item.split("=",1) for item in c.get("ipconfig0", "").split(",") if "=" in item)
assert c.get("description", "").rstrip("\n") == "linux-setup-"+owner
assert c.get("name") == name
assert network == {"ip":ip,"gw":gateway}
assert c.get("scsi0", "").startswith(pool+":")
' "$OWNER" "$VM_NAME" "$VM_IP/$PREFIX" "$GATEWAY" "$POOL"; then
        echo 'NG 同じ番号の別のVMがあります'; exit 21
    fi
else
    # 「!」で反転した失敗では止まらないため、ifで確認する
    if ls /etc/pve/nodes/*/qemu-server/"$VMID".conf /etc/pve/nodes/*/lxc/"$VMID".conf 2>/dev/null | match .; then
        echo 'NG 同じ番号のVMかCTがほかのサーバーにあります'; exit 21
    fi
    if ping -c 1 -W 2 "$VM_IP" >/dev/null; then echo 'NG VMのIPアドレスは使用中です'; exit 21; fi
    keys="$(mktemp)"
    trap 'rm -f "$keys"' EXIT
    printf '%s\n' "$SETUP_KEY" > "$keys"
    qm create "$VMID" --name "$VM_NAME" --ostype l26 \
        --description "linux-setup-$OWNER" --ciupgrade 0 \
        --cores "$CORES" --cpu host --memory "$MEMORY" --balloon 0 \
        --scsihw virtio-scsi-pci --net0 virtio,bridge=vmbr0 --agent enabled=1 \
        --serial0 socket --vga serial0 --onboot 1 \
        --scsi0 "$POOL:0,import-from=/var/lib/vz/template/iso/$FILE,discard=on" \
        --ide2 "$POOL:cloudinit" --boot order=scsi0 \
        --ipconfig0 "ip=$VM_IP/$PREFIX,gw=$GATEWAY" --nameserver "$DNS" \
        --ciuser "$VM_USER" --sshkeys "$keys"
fi
if ! grep -E '^scsi0: ' "/etc/pve/qemu-server/$VMID.conf" | match -E "size=$DISK_SIZE(,|\$)"; then
    qm disk resize "$VMID" scsi0 "$DISK_SIZE"
fi
qm status "$VMID" | match running || qm start "$VMID"
"""


# 全てのスクリプトの先頭に付ける。VMの起動直後はaptが使用中のことがあるため、待ってやり直す
PRELUDE = r"""
set -euo pipefail
export DEBIAN_FRONTEND=noninteractive LC_ALL=C
match() { grep "$@" >/dev/null; }
apt-get() { command apt-get -o DPkg::Lock::Timeout=600 "$@"; }
update_packages() { for _ in 1 2 3 4 5 6; do apt-get update -q && return 0; sleep 15; done; return 1; }
"""

RESUME_UNIT = r"""
cat > /etc/systemd/system/linux-proxmox-resume.service <<'UNIT'
[Unit]
Description=Resume Linux initial host setup
Wants=network-online.target
After=network-online.target
ConditionPathExists=!/root/linux-setup/handed-over
[Service]
Type=oneshot
Environment=HOME=/root
ExecStart=/bin/bash /root/Linux/platforms/setup/setup.sh proxmox --yes
TimeoutStartSec=infinity
UMask=0077
[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable linux-proxmox-resume.service
"""


######################################################################################################################################################
# Builderクラス
# 固定の物理6台とVM 3台を検証し、共通設定からクラスタ・Ceph・VM・引き継ぎまでを実行する。
######################################################################################################################################################
class Builder:
    ##################################################################################################################################################
    # __init__メソッド
    # 構築対象、diskのby-idと製造番号、VM対応、storage名、image取得先を確認して計画と所有印を用意する。
    # @param  self               : self
    # @param  connection         : 初回専用接続
    # @param  settings           : 設定
    # @param  url                : 資材取得先
    # @param  commit             : 配布する登録済みcommit
    # @return なし
    # @note   固定構成から外れた対象は操作前に拒否する。
    ##################################################################################################################################################
    def __init__(self, connection, settings, url, commit):
        self.connection, self.settings, self.url, self.commit = connection, settings, url, commit
        self.config = settings.get('proxmox') or {}
        self.network = settings['network']
        self.physical = load_hosts(settings, ['proxmox'])
        self.machines = load_hosts(settings, ['control_plane', 'workers'])
        load_hosts(settings, ['proxmox', 'control_plane', 'workers'])
        if {h['name'] for h in self.physical} != {f'pve-0{n}' for n in range(1, 7)}:
            raise SetupError('物理サーバーはpve-01〜06の6台に固定されています')
        if [h['name'] for h in self.machines] != ['ubuntu-101', 'ubuntu-201', 'ubuntu-301']:
            raise SetupError('Kubernetes VMの名前と順序が指定と違います')
        if not re.fullmatch(r'[a-z][a-z0-9-]{0,14}', str(self.config.get('cluster_name', ''))):
            raise SetupError('proxmox.cluster_name が正しくありません')
        self.secrets = self._secret_values(settings)
        by_name = {host['name']: host for host in self.physical}
        nodes = self.config.get('nodes') or []
        if [node.get('name') for node in nodes] != ['pve-01', 'pve-02', 'pve-03']:
            raise SetupError('クラスタとCephの対象はpve-01〜03だけです')
        self.cluster = []
        for node in nodes:
            name, disk = str(node.get('name')), str(node.get('osd_disk'))
            if name not in by_name:
                raise SetupError(f'proxmox.nodes のサーバーが nodes.proxmox にありません: {name}')
            if not re.fullmatch(r'/dev/disk/by-id/[A-Za-z0-9._-]+', disk) or re.search(r'-part\d+$', disk):
                raise SetupError(f'{name}: osd_disk は /dev/disk/by-id/ から始まる、disk全体の名前にしてください')
            serial = str(node.get('osd_serial') or '')
            if not serial or PLACEHOLDER in serial or not re.fullmatch(r'[A-Za-z0-9._-]+', serial):
                raise SetupError(f'{name}: osd_serial にCeph用diskの製造番号を記入してください')
            self.cluster.append(dict(by_name[name], disk=disk, serial=serial))
        if len({host['name'] for host in self.cluster}) != 3:
            raise SetupError('proxmox.nodes のサーバー名が重複しています')
        self.vms = self._vms()
        for key in ('cephfs_name', 'cephfs_data_pool', 'rbd_pool'):
            if not re.fullmatch(r'[a-z][a-z0-9_-]{0,31}', str(settings['storage'].get(key, ''))):
                raise SetupError('storage の名前が正しくありません')
        if settings['storage']['cephfs_data_pool'] != settings['storage']['cephfs_name'] + '_data':
            raise SetupError('CephFSのdata pool名はfilesystem名に_dataを付けてください')
        image = self.config.get('image') or {}
        daily = re.fullmatch(r'https://cloud-images\.ubuntu\.com/noble/\d{8}', str(image.get('url', ''))) and image.get('file') == 'noble-server-cloudimg-amd64.img'
        released = re.fullmatch(r'https://cloud-images\.ubuntu\.com/releases/noble/release-\d{8}(?:\.\d+)?', str(image.get('url', ''))) and image.get('file') == 'ubuntu-24.04-server-cloudimg-amd64.img'
        if not daily and not released:
            raise SetupError('Ubuntu imageは日付を固定した公式noble amd64を指定してください')
        self.plan = {
            'proxmox': self.config, 'network': self.network, 'storage': settings['storage'],
            'hosts': [{key: h[key] for key in ('name', 'ip', 'user')} for h in [*self.physical, *self.machines]]
        }
        connection.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.public_key = connection.ensure_setup_key()
        owner = connection.state / 'owner'
        if not owner.exists():
            import uuid
            owner.write_text(str(uuid.uuid4()), encoding='ascii')
        self.owner = owner.read_text(encoding='ascii').strip()

    ##################################################################################################################################################
    # accept_planメソッド
    # 開始済み計画との相違を検査し、まだ未使用のdiskと未作成VMだけ修正を受け付けて保存する。
    # @param  self               : self
    # @return なし
    # @note   作成済み対象や固定項目の変更は、計画削除で回避させず停止する。
    ##################################################################################################################################################
    def accept_plan(self):
        saved = self.connection.state / 'plan.json'
        if saved.exists() and (self.connection.state / 'started').exists():
            old = json.loads(saved.read_text(encoding='utf-8'))
            candidate = json.loads(json.dumps(old))

            ##########################################################################################################################################
            # differences 関数
            # 辞書・同じ長さの配列を辿り、新旧計画で値が違う項目パスだけを集める。
            # @param  left               : 保存済み計画側の比較値
            # @param  right              : 今回の計画側の比較値
            # @param  prefix             : 現在の項目パス
            # @return 値                  : 差のあるパスの一覧。秘密の値は含めない
            ##########################################################################################################################################
            def differences(left, right, prefix=''):
                if isinstance(left, dict) and isinstance(right, dict):
                    return [path for key in sorted(left.keys() | right.keys()) for path in differences(left.get(key), right.get(key), prefix + ('.' if prefix else '') + key)]
                if isinstance(left, list) and isinstance(right, list) and len(left) == len(right):
                    return [path for index, (a, b) in enumerate(zip(left, right)) for path in differences(a, b, f'{prefix}[{index}]')]
                return [prefix] if left != right else []

            ##########################################################################################################################################
            # refuse 関数
            # 開始済み計画の不許可の差を、項目名と元へ戻す案内で伝える。
            # @param  paths              : 相違する項目名
            # @return なし
            # @note   返らずSetupError。
            ##########################################################################################################################################
            def refuse(paths):
                raise SetupError(
                    '開始済みの設定が変わっています: ' + ', '.join(paths) +
                    '。plan.jsonの対象設定へ戻してください。作成済みVM・OSDの変更は復旧手順で行い、plan.jsonを削除して回避しないでください'
                )
            mutable = ('proxmox.nodes[', 'proxmox.vms[', 'hosts[6]', 'hosts[7]', 'hosts[8]')
            fixed = [path for path in differences(old, self.plan) if not path.startswith(mutable)]
            if fixed:
                refuse(fixed)
            for index, item in enumerate(self.plan['proxmox']['nodes']):
                before = old['proxmox']['nodes'][index]
                if item != before:
                    state = self.execute(
                        self.host(before['name']), '以前のdiskが未使用か確認', DISK_CHECK,
                        DISK=before['osd_disk'], SERIAL=before['osd_serial']
                    ).strip()
                    if state == 'blank':
                        candidate['proxmox']['nodes'][index] = item
            for index, item in enumerate(self.plan['proxmox']['vms']):
                before = old['proxmox']['vms'][index]
                host_index = next(i for i, entry in enumerate(old['hosts']) if entry['name'] == before['name'])
                if item != before or old['hosts'][host_index] != self.plan['hosts'][host_index]:
                    result = self.execute(
                        self.host(before['node']), '以前のVMの有無を確認',
                        'pvesh get /cluster/resources --type vm --output-format json\n'
                    )
                    if all(int(vm['vmid']) != before['vmid'] for vm in json.loads(result)):
                        candidate['proxmox']['vms'][index] = item
                        candidate['hosts'][host_index] = self.plan['hosts'][host_index]
            if candidate != self.plan:
                refuse(differences(candidate, self.plan))
        private_write(saved, json.dumps(self.plan))

    ##################################################################################################################################################
    # _secret_valuesメソッド
    # 秘密やURLに関係する設定値を集め、ログの伏せ字処理に使う。
    # @param  settings           : 伏せ字判定に使う秘密を含む設定
    # @return 一覧                 : 長い順に並べた秘密の値
    ##################################################################################################################################################
    @staticmethod
    def _secret_values(settings):
        found = set()

        ##############################################################################################################################################
        # walk 関数
        # 設定を再帰的に辿り、認証・アドレスを示す項目名の値を収集する。
        # @param  value              : 現在の部分構造
        # @param  key                : 項目名
        # @return なし
        # @note   外側の集合へ値を追加する。
        ##############################################################################################################################################
        def walk(value, key=''):
            if isinstance(value, dict):
                for name, item in value.items():
                    walk(item, str(name))
            elif isinstance(value, list):
                for item in value:
                    walk(item, key)
            elif re.search(r'password|token|secret|key|webhook|url|domain|email', key) and str(value):
                found.add(str(value))
        walk(settings)
        return sorted(found, key=len, reverse=True)

    ##################################################################################################################################################
    # _vmsメソッド
    # VMIDと配置ホストを固定の3組へ限定し、CPU・メモリー・disk書式とnode対応を検査する。
    # @param  self               : self
    # @return 値 : 接続先設定を結び付けたVM一覧。重複や不足はSetupError
    ##################################################################################################################################################
    def _vms(self):
        hosts = {host['name']: host for host in self.machines}
        result = []
        for vm in self.config.get('vms') or []:
            name = str(vm.get('name'))
            expected = {'ubuntu-101': (101, 'pve-01'), 'ubuntu-201': (201, 'pve-02'), 'ubuntu-301': (301, 'pve-03')}
            if name not in expected or (vm.get('vmid'), vm.get('node')) != expected[name]:
                raise SetupError('VMIDと配置先は101/pve-01、201/pve-02、301/pve-03に固定されています')
            if name not in hosts or str(vm.get('node')) not in {host['name'] for host in self.cluster}:
                raise SetupError(f'proxmox.vms の名前か作成先が正しくありません: {name}')
            for key in ('vmid', 'cores', 'memory'):
                if type(vm.get(key)) is not int or vm[key] <= 0:
                    raise SetupError(f'{name}: {key} は数字にしてください')
            if not re.fullmatch(r'[1-9]\d*G', str(vm.get('disk'))):
                raise SetupError(f'{name}: disk は 48G のように書いてください')
            result.append(dict(vm, host=hosts[name]))
        if {vm['name'] for vm in result} != set(hosts) or len({vm['vmid'] for vm in result}) != len(hosts):
            raise SetupError('proxmox.vms と nodes のKubernetes VMが一致しません')
        return result

    ##################################################################################################################################################
    # hostメソッド
    # クラスタ対象3台の中から指定ホストを取り出す。
    # @param  self               : self
    # @param  name               : ホスト名
    # @return 値                  : ホスト設定。対象外は見つからず例外になる
    ##################################################################################################################################################
    def host(self, name):
        return next(host for host in self.cluster if host['name'] == name)

    ##################################################################################################################################################
    # roleメソッド
    # クラスタ・VMの固定役割を返し、それ以外はProxmoxの有無を調べてpve-06との区別を確かめる。
    # @param  self               : self
    # @param  host               : 対象ホスト設定
    # @return 値 : cluster、control-plane、worker、physical、otherのいずれか
    ##################################################################################################################################################
    def role(self, host):
        if host['name'] in {item['name'] for item in self.cluster}:
            return 'cluster'
        if host['name'] in {item['name'] for item in self.machines}:
            return 'control-plane' if host['name'] == self.machines[0]['name'] else 'worker'
        code = self.connection.with_key(host, 'test -d /etc/pve\n').returncode
        if code not in (0, 1):
            raise SetupError(f'{host["name"]}: サーバーの種類を確認できませんでした')
        if (host['name'] == 'pve-06') != (code == 1):
            raise SetupError('物理サーバーの種類が設定と違います')
        return 'other' if code else 'physical'

    ##################################################################################################################################################
    # executeメソッド
    # 対象名と失敗停止の共通処理を付けて実行し、伏せ字済みの詳細を所有者限定ログへ保存する。
    # @param  self               : self
    # @param  host               : 操作先サーバーの接続設定
    # @param  action             : 操作名
    # @param  script             : 本文
    # @param  root               : sudoを使うか
    # @param  values             : スクリプト内の変数
    # @return 値                  : 成功時の標準出力。失敗時は固定エラーだけを表示して停止する
    ##################################################################################################################################################
    def execute(self, host, action, script, root=True, **values):
        # 途中のコマンドが続きの処理を入力として読み取らないように、入力を切り離す
        identity = 'test "$(hostname -s)" = "$EXPECTED_HOST" || exit 21\n'
        text = with_values('main() {\n' + PRELUDE + identity + script + '\n}\nmain </dev/null\n', EXPECTED_HOST=host['name'], **values)
        run = self.connection.with_sudo if root else self.connection.with_key
        result = run(host, text)
        output = result.stdout + result.stderr
        for secret in self.secrets:
            output = output.replace(secret, '***')
        output = re.sub(r'-----BEGIN [^-]+-----[\s\S]*?-----END [^-]+-----', '[KEY REDACTED]', output)
        output = re.sub(r'(?:ssh-(?:rsa|ed25519)|ecdsa-\S+)\s+\S+', '[PUBLIC KEY REDACTED]', output)
        output = re.sub(r'(?i)\b(?:https?://\S+|[\w.+-]+@[\w.-]+|(?:[a-z0-9-]+\.)+[a-z]{2,}(?::\d+)?(?:/\S*)?)', '[ADDRESS REDACTED]', output)
        output = re.sub(r'\b[A-Za-z0-9+/]{32,}={0,2}\b', '[OPAQUE VALUE REDACTED]', output)
        folder = self.connection.state / 'logs'
        folder.mkdir(mode=0o700, exist_ok=True)
        log = folder / f'{host["name"]}.log'
        log.touch(mode=0o600)
        with log.open('a', encoding='utf-8') as file:
            file.write(f'{time.strftime("%F %T")} {action} exit={result.returncode}\n')
            file.write(output + '\n')
        # 資材自身の固定エラーだけを画面へ出す。外部出力の任意のNG行は出さない。
        known = set(re.findall(r"echo '((?:NG|NEED) [^']+)'", script))
        known.update(re.findall(r"print\('((?:NG|NEED) [^']+)'", script))
        for line in (result.stdout + '\n' + result.stderr).splitlines():
            if line in known or script in (CEPH_AUTH, CEPH_VERIFY, CEPH_POOLS) and re.fullmatch(r'NG Ceph key=(?:(?:mon|mgr|osd|mds|client)\.[A-Za-z0-9_.-]{0,100}|unknown) type=(?:aes|none|unknown)', line):
                print(line, flush=True)
        if result.returncode:
            raise SetupError(f'{host["name"]}: {action}に失敗しました（終了コード {result.returncode}）。記録: {log}')
        if host['name'].startswith('pve-') and script in (
            BASE, FIREWALL, FIREWALL_KEEP, TAILSCALE, CLONE, SETTINGS, CLUSTER_CREATE,
            ROOT_KEY, ALLOW_ROOT_KEY, CLUSTER_JOIN, CEPH_INSTALL, CEPH_INIT, CEPH_MON, CEPH_DAEMONS, CEPH_AUTH,
            CEPH_OSD, CEPH_POOLS, IMAGE, VM_CREATE, RESUME_UNIT
        ):
            recorded = self.connection.with_sudo(host, 'python3 /var/lib/linux-setup-baseline/runtime.py checkpoint\n')
            if recorded.returncode:
                raise SetupError(host['name'] + ': 変更後の記録を保存できないため停止しました')
        print(f'{host["name"]}: {action} 完了', flush=True)
        return result.stdout

    ##################################################################################################################################################
    # firewall_portsメソッド
    # 追加の許可・拒否portを検査し、SSHとProxmox管理portの閉鎖を拒否する。
    # @param  self               : self
    # @param  host               : 対象ホスト
    # @return 値                  : 許可と拒否のprotocol・port一覧
    ##################################################################################################################################################
    def firewall_ports(self, host):
        rules = (self.settings.get('firewall') or {}).get(host['name'], {})

        ##############################################################################################################################################
        # ports 関数
        # 指定種別のルールをprotocolと整数portへ正規化し、不正な範囲を拒否する。
        # @param  key                : allowまたはclose
        # @return 値                  : protocol・portの組の一覧
        ##############################################################################################################################################
        def ports(key):
            entries = []
            for entry in rules.get(key, []):
                if not isinstance(entry, dict) or entry.get('protocol') not in ('tcp', 'udp') or type(entry.get('port')) is not int or not 1 <= entry['port'] <= 65535:
                    raise SetupError('firewallのport指定はprotocol: tcp/udp、port: 1〜65535にしてください')
                entries.append((entry['protocol'], entry['port']))
            return entries
        allowed, closed = ports('allow'), ports('close')
        if any(port in (22, 8006) for _, port in closed):
            raise SetupError('管理用portをcloseには指定できません')
        return allowed, closed

    ##################################################################################################################################################
    # inspect_common_portsメソッド
    # pve-04〜06の待ち受けを全台分調べ、未確認portをまとめて示して変更前に止める。
    # @param  self               : self
    # @return なし
    # @note   設定すべき項目の例を案内する。
    ##################################################################################################################################################
    def inspect_common_ports(self):
        messages = []
        for host in self.physical[3:]:
            allowed, closed = self.firewall_ports(host)
            listening = self.execute(host, '既存の待ち受けport確認', 'ss -H -lntup\n')
            pending = unapproved_listeners(listening, self.role(host), allowed, closed)
            if pending:
                messages.append(host['name'] + ': ' + ', '.join(pending))
        if messages:
            raise SetupError(
                '未確認の待ち受けport（3台を確認済み）:\n' + '\n'.join(messages) +
                '\n設定例: firewall: {pve-04: {allow: [{protocol: tcp, port: 8080}], close: []}}\n'
                '必要なportはallow、閉じてよいportはcloseへ記入してください。ufwは変更していません'
            )

    ##################################################################################################################################################
    # commonメソッド
    # OS共通設定、保護先確認付きfirewall、物理だけのTailscale、同じcommitの資材取得を行う。
    # @param  self               : self
    # @param  host               : 共通設定を適用するサーバーの接続情報
    # @param  extra              : VMなどに必要な追加パッケージ
    # @return なし
    # @note   firewall変更後の接続確認に失敗したら自動復旧予約を残す。
    ##################################################################################################################################################
    def common(self, host, extra=''):
        from security.node_guard_control import install_script; from security.node_guard_control import management_sources, web_sources, legacy_web_sources
        role = self.role(host)
        allowed, closed = self.firewall_ports(host)
        if host['name'].startswith('pve-'):
            self.execute(host, '旧cronの停止と実行中ジョブの確認', 'python3 /var/lib/linux-setup-baseline/runtime.py quiesce-cron\n')
        self.execute(host, '共通設定', BASE, EXTRA_PACKAGES=extra)
        if extra == 'qemu-guest-agent':
            self.execute(host, 'guest agentの起動', 'systemctl start qemu-guest-agent\n')
        if host['name'] in ('pve-04', 'pve-05', 'pve-06'):
            listening = self.execute(host, '既存の待ち受けport確認', 'ss -H -lntup\n')
            pending = unapproved_listeners(listening, role, allowed, closed)
            if pending:
                raise SetupError(
                    host['name'] + ': 未確認の待ち受けport: ' + ', '.join(pending) +
                    '。firewallのallowまたはcloseに指定してください。ufwは変更していません'
                )
        protected = self.settings['safety']['protected_hosts'] if host['name'] in ('pve-04', 'pve-05') else []
        for entry in protected:
            if type(entry.get('probe_port')) is not int or not 1 <= entry['probe_port'] <= 65535:
                raise SetupError('safety.protected_hostsのprobe_portを記入してください')
        if protected:
            self.execute(host, '保護対象への変更前の到達確認', PROTECTED_REACHABLE, PROTECTED=json.dumps(protected))
        self.execute(
            host, 'ufwの設定', FIREWALL, LAN=self.network['lan_cidr'], ROLE=role,
            MANAGEMENT=management_sources(self.settings), WEB_SOURCES=web_sources(self.settings, host['name']),
            WEB_LEGACY=legacy_web_sources(self.settings, host['name']),
            EXTRA_ALLOWED='\n'.join(f'{protocol} {port}' for protocol, port in allowed),
            EXTRA_CLOSED='\n'.join(f'{protocol} {port}' for protocol, port in closed)
        )
        # 新しい接続ができない場合は予約を残し、自動解除に任せる
        if protected:
            self.execute(host, '保護対象への変更後の到達確認', PROTECTED_REACHABLE, PROTECTED=json.dumps(protected))
        self.execute(host, 'ufwの確定', FIREWALL_KEEP)
        if host['name'] in ('ubuntu-101', 'ubuntu-201', 'ubuntu-301'):
            self.execute(host, 'VMの送信と転送の制限', install_script(self.settings, host['name']))
            self.execute(host, '新しいSSH接続でVMの制限を確定', 'python3 /etc/linux-node-guard/runtime.py commit\n')
        if host['name'] not in {item['name'] for item in self.machines}:
            key = str((self.settings.get('tailscale') or {}).get('auth_key') or '')
            self.execute(host, 'Tailscaleの導入', TAILSCALE, AUTH_KEY='' if PLACEHOLDER in key else key)
        self.execute(host, 'Linuxの取得', CLONE, root=False, URL=self.url, COMMIT=self.commit)
        if host['name'] != 'ubuntu-101':
            from core.settings_scope import for_host
            scoped = yaml.safe_dump(for_host(self.settings, host['name']), allow_unicode=True)
            self.execute(
                host, '台別の通知設定の配置', SETTINGS_SCOPED, root=False, SETTINGS_TEXT=scoped
            )

    ##################################################################################################################################################
    # inspectメソッド
    # クラスタ3台の既存環境・disk・版を照合し、必要な再起動をCeph正常性の確認付きで順次行う。
    # @param  self               : self
    # @return 値 : pve-01の再起動予約時はTrue、それ以外はFalse。pve-04・05は対象外
    ##################################################################################################################################################
    def inspect(self):
        versions = set()
        reboots = []
        for host in self.cluster:
            output = self.execute(host, 'クラスタ・Cephの事前確認', INSPECT, NODE=host['name'], IP=host['ip'], CLUSTER=self.config['cluster_name'], DISK=host['disk'], OWNER=self.owner)
            versions.update(line for line in output.splitlines() if line.startswith('VERSION '))
            self.execute(host, 'Ceph用diskの識別', DISK_CHECK, DISK=host['disk'], SERIAL=host['serial'])
            if 'REBOOT' in output.splitlines():
                reboots.append(host)
        if len(versions) != 1:
            raise SetupError('Proxmoxの版が3台で違います。版をそろえてから、もう一度実行してください')
        for host in sorted(reboots, key=lambda h: h['name'] == 'pve-01'):
            self.execute(host, '再起動前のCeph正常性確認', CEPH_REBOOT_CHECK)
            if host['name'] == 'pve-01':
                self.execute(host, '再起動後の再開登録', RESUME_UNIT)
            before = self.execute(host, '起動識別の記録', 'cat /proc/sys/kernel/random/boot_id\n').strip()
            self.execute(host, '再起動の予約', 'systemd-run --unit=linux-initial-reboot --on-active=5 systemctl reboot\n')
            if host['name'] == 'pve-01':
                return True
            for _ in range(120):
                time.sleep(5)
                result = self.connection.with_key(host, 'cat /proc/sys/kernel/random/boot_id\n')
                if result.returncode == 0 and result.stdout.strip() and result.stdout.strip() != before:
                    break
            else:
                raise SetupError('再起動後の復帰を確認できませんでした')
            self.execute(host, '再起動後のCeph正常性確認', CEPH_REBOOT_CHECK)
        return False

    ##################################################################################################################################################
    # build_clusterメソッド
    # pve-01でクラスタを作り、確認済みhost keyとnode固有root公開鍵でpve-02・03を参加させる。
    # @param  self               : self
    # @return なし
    # @note   quorumが確認できるまで次へ進まない。
    ##################################################################################################################################################
    def build_cluster(self):
        first = self.cluster[0]
        self.execute(first, 'クラスタの作成', CLUSTER_CREATE, CLUSTER=self.config['cluster_name'], OWNER=self.owner)
        known = next(
            line for line in self.connection.known_hosts.read_text(encoding='utf-8').splitlines()
            if line.split()[0] == first['ip'] and line.split()[1] == 'ssh-ed25519'
        )
        for host in self.cluster[1:]:
            output = self.execute(host, 'サーバー間の鍵の確認', ROOT_KEY)
            key = next(line[7:] for line in output.splitlines() if line.startswith('PUBLIC '))
            self.execute(first, f'{host["name"]}の鍵の登録', ALLOW_ROOT_KEY, NODE_KEY=key)
            self.execute(host, 'クラスタへの参加', CLUSTER_JOIN, KNOWN_HOST=known, FIRST_IP=first['ip'], FIRST_NODE=first['name'], IP=host['ip'], OWNER=self.owner)

    ##################################################################################################################################################
    # build_cephメソッド
    # 対象3台へCephを導入し、所有印付き初期化、daemon、空diskのOSD、poolを順に構築する。
    # @param  self               : self
    # @return なし
    # @note   最終正常性の確認失敗でVM作成へ進まない。
    ##################################################################################################################################################
    def build_ceph(self):
        first, storage = self.cluster[0], self.settings['storage']
        for host in self.cluster:
            self.execute(host, 'Cephの導入', CEPH_INSTALL)
        self.execute(first, 'Cephの初期化', CEPH_INIT, NETWORK=self.network['lan_cidr'], OWNER=self.owner)
        self.execute(first, '最初のCeph monitorの作成', CEPH_MON, NODE=first['name'])
        self.execute(first, 'Cephの認証方式の確認', CEPH_AUTH)
        for host in self.cluster:
            self.execute(host, 'Ceph monitor・managerの作成', CEPH_DAEMONS, NODE=host['name'])
        for host in self.cluster:
            self.execute(host, 'Ceph OSD・MDSの作成', CEPH_OSD, NODE=host['name'], DISK=host['disk'], SERIAL=host['serial'])
        self.execute(
            first, 'Ceph poolの作成と正常性の確認', CEPH_POOLS, COUNT=str(len(self.cluster)), RBD_POOL=storage['rbd_pool'],
            FS_NAME=storage['cephfs_name'], DATA_POOL=storage['cephfs_data_pool']
        )
        self.execute(first, 'Ceph構築後の認証確認', CEPH_VERIFY)

    ##################################################################################################################################################
    # build_vmsメソッド
    # 検証済みimageからVMを作り、cloud-init完了後に管理認証を設定する。
    # @param  self               : self
    # @return なし
    # @note   SSH起動待ち以外のcloud-init障害では停止する。
    ##################################################################################################################################################
    def build_vms(self):
        image = self.config['image']
        prefix = str(ipaddress.ip_network(self.network['lan_cidr']).prefixlen)
        for vm in self.vms:
            node, host = self.host(vm['node']), vm['host']
            self.execute(node, 'Ubuntuの取得と署名の確認', IMAGE, URL=image['url'], FILE=image['file'], SIGNER=UBUNTU_KEY)
            self.execute(
                node, f'{vm["name"]}の作成', VM_CREATE, VMID=str(vm['vmid']), VM_NAME=vm['name'], VM_IP=host['ip'], PREFIX=prefix,
                GATEWAY=self.network['gateway'], DNS=self.network['dns_servers'][0], VM_USER=host['user'], VM_PASSWORD=host['password'],
                SETUP_KEY=self.public_key, CORES=str(vm['cores']), MEMORY=str(vm['memory']), DISK_SIZE=vm['disk'],
                POOL=self.settings['storage']['rbd_pool'], FILE=image['file'], OWNER=self.owner
            )
        for vm in self.vms:
            for _ in range(60):
                result = self.connection.with_key(vm['host'], 'cloud-init status --wait --format json </dev/null\n')
                if result.returncode == 255:
                    time.sleep(5)
                    continue
                if cloud_init_ready(result.returncode, result.stdout):
                    if result.returncode == 2:
                        print(f'{vm["name"]}: cloud-initは警告ありで完了しました。警告を個別ログへ記録します')
                        self.execute(vm['host'], 'cloud-initの警告記録', 'cloud-init status --format json || test "$?" -eq 2\n', root=False)
                    break
            else:
                raise SetupError(f'{vm["name"]}: VMの起動を確認できませんでした')
            # 照合までは構築専用鍵だけを使い、sudoのパスワードも渡さない。
            guest = self.connection.with_key(vm['host'], with_values(GUEST_AGENT, VM_NAME=vm['name']))
            if guest.returncode:
                raise SetupError('VMのguest agentを準備できません')
            response = self.execute(self.host(vm['node']), 'VMの初回ホスト鍵の取得', GUEST_KEY, VMID=str(vm['vmid']))
            verify_guest_key(self.connection.known_hosts, vm['host']['ip'], response)
            self.execute(
                vm['host'], '管理ユーザーのパスワード設定',
                'printf "%s:%s\\n" "$VM_USER" "$VM_PASSWORD" | chpasswd\n',
                VM_USER=vm['host']['user'], VM_PASSWORD=vm['host']['password']
            )

    ##################################################################################################################################################
    # deliver_settingsメソッド
    # 初回root認証を除去した設定原本を、管理VMの資材へ所有者限定で引き継ぐ。
    # @param  self               : self
    # @param  text               : コメント付きの設定原本
    # @return なし
    ##################################################################################################################################################
    def deliver_settings(self, text):
        # 最初の接続だけに使うrootのパスワードは、引き継がない。
        text = without_root_passwords(text)
        self.execute(self.machines[0], '設定ファイルの引き継ぎ', SETTINGS, root=False, SETTINGS_TEXT=text + '\n')


######################################################################################################################################################
# confirm 関数
# 対象ホスト・Ceph用disk・VM配置と資源量を示して、構築前の対話承認を求める。
# @param  builder            : 検証済みの構築計画
# @return なし
# @note   確認なしでは開始しない。
######################################################################################################################################################
def confirm(builder):
    print('次の内容で構築します。')
    print('  共通設定: ' + '、'.join(host['name'] for host in builder.physical))
    print('  クラスタとCeph: ' + '、'.join(host['name'] for host in builder.cluster))
    for host in builder.cluster:
        print(f'    {host["name"]} のCeph用disk: {host["disk"]}（未使用の場合だけ使う）')
    for vm in builder.vms:
        print(f'  VM {vm["vmid"]} {vm["name"]}: {vm["node"]}、{vm["cores"]}CPU、{vm["memory"]}MB、{vm["disk"]}')
    if not sys.stdin.isatty():
        raise SetupError('確認の入力ができません。内容を確認済みの場合は --yes を付けてください')
    if input('続ける場合は yes と入力してください: ') != 'yes':
        raise SetupError('中止しました')


######################################################################################################################################################
# git 関数
# 指定資材でGitの照会を実行し、成功した標準出力を返す。
# @param  root               : 資材のルート
# @param  args               : 照会引数
# @return 値                  : 末尾の改行を除いた出力。コマンド失敗は例外
######################################################################################################################################################
def git(root, *args):
    return subprocess.run(['git', '-C', str(root), *args], capture_output=True, text=True, check=True).stdout.strip()


######################################################################################################################################################
# main 関数
# pve-01のroot・未変更資材・秘密の権限を確認し、承認と排他の下で構築から管理VMへの引き継ぎを進める。
# @return 完了0、鍵貼付待ち3、再起動予約75、失敗1
# @note 引継ぎ後の原本削除は別の照合と対話を要求する。
######################################################################################################################################################
def main():
    parser = argparse.ArgumentParser(description='サーバーの共通設定、クラスタ、Ceph、VMを構築する')
    parser.add_argument('settings')
    parser.add_argument('--yes', action='store_true', help='確認の入力を省略する')
    parser.add_argument('--remove-source-settings', action='store_true', help='引き継ぎを照合後、確認を取ってpve-01の設定原本を消す')
    args = parser.parse_args()
    try:
        if socket.gethostname().split('.')[0] != 'pve-01' or os.geteuid() != 0:
            raise SetupError('pve-01のrootで実行してください')
        path, root = Path(args.settings), Path(__file__).resolve().parents[2]
        if path.stat().st_mode & 0o077:
            raise SetupError('settings_secret.yml をほかのユーザーが読める状態です。chmod 600 を実行してください')
        text = path.read_text(encoding='utf-8')
        connection = Connection(STATE_DIR)
        if (connection.state / 'handed-over').exists():
            if args.remove_source_settings:
                data = yaml.safe_load(text)
                controller = load_hosts(data, ['control_plane'])[0]
                transferred = without_root_passwords(text) + '\n'
                script = 'set -euo pipefail\n[ "$(hostname -s)" = ubuntu-101 ]\n' + settings_check(transferred.encode())
                result = connection.with_key(controller, script, key=STATE_DIR / 'login-keys/ubuntu-101/id_ed25519')
                if result.returncode:
                    raise SetupError('ubuntu-101の引き継ぎ済み設定を照合できません。原本は残します')
                if not sys.stdin.isatty() or input('pve-01のsettings_secret.yml原本を消す場合は remove と入力してください: ') != 'remove':
                    raise SetupError('原本の削除を中止しました')
                path.unlink()
                from teardown.host_baseline import checkpoint
                checkpoint()
                print('引き継ぎ内容の一致を確認し、pve-01の設定原本を削除しました')
                return 0
            print('サーバーの構築は完了済みです。ubuntu-101の~/Linuxで次の手順へ進んでください')
            return 0
        if args.remove_source_settings:
            raise SetupError('引き継ぎが完了していないため原本は削除しません')
        data = yaml.safe_load(text)
        from security.password_policy import policy_errors
        errors = policy_errors(data)
        if errors:
            raise SetupError('; '.join(errors))
        owner = str(data.get('github', {}).get('owner', ''))
        repo = str(data.get('github', {}).get('repo', ''))
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{0,38}', owner) or repo != 'Linux':
            raise SetupError('github.owner と github.repo を記入してください')
        if git(root, 'status', '--porcelain', '--untracked-files=normal'):
            raise SetupError('登録済みの変更のないLinuxで実行してください')
        if root != Path('/root/Linux'):
            raise SetupError('再起動後の再開のため、資材は/root/Linuxに配置してください')
        # 同時起動で鍵やVMの作成が競合しないよう、実行中はロックを保持する。
        import fcntl
        connection.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        recovery_state = Path('/var/lib/linux-incident')
        recovery_state.mkdir(mode=0o700, exist_ok=True)
        controller_lock = (recovery_state / 'controller.lock').open('a')
        fcntl.flock(controller_lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        lock = (connection.state / 'running.lock').open('a')
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        builder = Builder(connection, data, f'https://github.com/{owner}/{repo}.git', git(root, 'rev-parse', 'HEAD'))
        if not args.yes:
            confirm(builder)
        confirm_key_deletions(connection, [*builder.physical, *builder.machines])
        builder.accept_plan()
        private_write(connection.state / 'started', 'started\n')
        code = replace_all_keys(connection, builder.physical)
        if code:
            return code
        for host in builder.physical:
            builder.execute(host, '旧cronの停止と実行中ジョブの確認', 'python3 /var/lib/linux-setup-baseline/runtime.py quiesce-cron\n')
        from confirmation.run.confirmation_build import observe as observe_protected
        observe_protected(connection, [*builder.physical, *builder.machines], data, git(root, 'rev-parse', 'HEAD'), 'before')
        builder.inspect_common_ports()
        for host in builder.physical:
            builder.common(host)
        if builder.inspect():
            print('pve-01は再起動後に自動で構築を再開します')
            return 75
        builder.build_cluster()
        builder.build_ceph()
        builder.build_vms()
        code = replace_all_keys(connection, builder.machines)
        if code:
            return code
        for host in builder.machines:
            builder.common(host, 'qemu-guest-agent')
        from security.controller_recovery import install
        install(builder)
        builder.deliver_settings(text)
        observe_protected(connection, [*builder.physical, *builder.machines], data, git(root, 'rev-parse', 'HEAD'), 'after')
        hand_over(connection, builder.machines[0], [*builder.physical, *builder.machines])
        for host in builder.physical:
            builder.execute(host, '変更後の状態の記録', 'python3 /var/lib/linux-setup-baseline/runtime.py checkpoint\n')
        # 引き継ぎ後は機密値を伏せた詳細ログも不要になる。
        for log in (connection.state / 'logs').glob('*.log'):
            log.unlink()
        subprocess.run(['systemctl', 'disable', 'linux-proxmox-resume.service'], capture_output=True, check=False)
        print(f'サーバーの構築が完了しました。以後は {builder.machines[0]["name"]} の ~/Linux で作業します')
        return 0
    except SetupError as error:
        print(f'ERROR: {error}', file=sys.stderr)
    except (OSError, subprocess.SubprocessError, KeyError, IndexError, StopIteration, TypeError, ValueError, yaml.YAMLError) as error:
        # 例外の本文には設定値が含まれることがあるため、種類だけを表示する。
        print(f'ERROR: 設定の不足か予期しない応答で中断しました（{type(error).__name__}）', file=sys.stderr)
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
