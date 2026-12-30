######################################################################################################################################################
# ファイル   : ssh_keys.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Replace every SSH login key: enter once, create new keys on each server, verify, then discard the old ones."""
from pathlib import Path
import sys
import argparse
import base64
import hashlib
import http.client
import ipaddress
import json
import os
import re
import shlex
import socket
import ssl
import struct
import subprocess
import tempfile
import time
import urllib.parse

# 直接実行でもsetupの共通部品を読み込めるよう、基点をそろえる。
sys.path.insert(0, str(next(parent for parent in Path(__file__).resolve().parents if (parent / 'setup.sh').is_file() and (parent / 'site.yml').is_file())))

import yaml

ROOT = Path(__file__).resolve().parents[3]






STATE_DIR = Path.home() / 'linux-setup'
PLACEHOLDER = '環境に合わせてください'

# rootで実行する。管理ユーザーとsudoを用意し、setup.sh専用の公開鍵を登録する。
REGISTER = (Path(__file__).with_name('register_key.py')).read_text(encoding='utf-8')
INSTALL = 'runuser -u "$TARGET_USER" -- /usr/bin/python3 -I - "$SETUP_KEY" add <<\'PUBLIC_KEY\'\n' + REGISTER + 'PUBLIC_KEY\n'
PREPARE = r"""
set -eu
test "$(hostname -s)" = "$EXPECTED_HOST" || exit 21
if [ -d /etc/pve ]; then
    . /etc/os-release
    test "$ID" = debian && test "$VERSION_CODENAME" = trixie || exit 21
    cat > /etc/apt/sources.list.d/proxmox.sources <<'EOF'
Types: deb
URIs: http://download.proxmox.com/debian/pve
Suites: trixie
Components: pve-no-subscription
Signed-By: /usr/share/keyrings/proxmox-archive-keyring.gpg
EOF
    for f in pve-enterprise ceph; do
        s="/etc/apt/sources.list.d/${f}.sources"
        if [ -f "$s" ] && grep -q 'enterprise.proxmox.com' "$s" && ! grep -q '^Enabled:' "$s"; then
            echo 'Enabled: no' >> "$s"
        fi
    done
fi
command -v sudo >/dev/null || { apt-get update -q; DEBIAN_FRONTEND=noninteractive apt-get install -y -q sudo; }
if ! id "$TARGET_USER" >/dev/null 2>&1; then
    useradd --create-home --shell /bin/bash "$TARGET_USER"
fi
test "$(id -u "$TARGET_USER")" != 0 || exit 21
printf '%s:%s\n' "$TARGET_USER" "$TARGET_PASSWORD" | chpasswd
usermod -aG sudo "$TARGET_USER"
""" + INSTALL + r"""
case "$EXPECTED_HOST" in
    pve-0[1-6]) python3 /var/lib/linux-setup-baseline/runtime.py checkpoint ;;
esac
"""

# 管理ユーザーで実行する。サーバーの中で鍵を作り、公開鍵を追加する。古い鍵はまだ残す。
CREATE = r"""
set -eu
umask 077
test ! -L "$HOME/.ssh"
work="$(mktemp -d)"
trap 'rm -rf "$work"' EXIT
ssh-keygen -q -t ed25519 -N '' -C "$KEY_NAME" -f "$work/key"
printf '\n%s\n' "$(cat "$work/key.pub")" >> "$HOME/.ssh/authorized_keys"
echo "PRIVATE $(base64 < "$work/key" | tr -d '\n')"
echo "PUBLIC $(cat "$work/key.pub")"
"""

# 管理ユーザーで実行する。新しい鍵での接続を確かめた後に、.sshを新しい公開鍵だけにする。
DISCARD = r"""
set -eu
umask 077
test ! -L "$HOME/.ssh"
cd "$HOME/.ssh"
printf '%s\n%s\n' "$SETUP_KEY" "$LOGIN_KEY" > authorized_keys.new
mv -f authorized_keys.new authorized_keys
find . -mindepth 1 ! -path ./authorized_keys -print -delete | sed 's/^/DISCARDED /'
"""

# rootで実行する。Proxmox自身のid_rsa以外の接続鍵を残さない。
DISCARD_ROOT = r"""
set -eu
file="$ROOT_SSH/authorized_keys"
[ -e "$file" ] || exit 0
kept="$(mktemp)"
trap 'rm -f "$kept"' EXIT
if [ "$NATIVE_ROOT" = yes ] && [ -f "$ROOT_SSH/id_rsa.pub" ]; then
    pub="$ROOT_SSH/id_rsa.pub"
    blob="$(awk '{print $2}' "$pub")"
    awk -v blob="$blob" '$2 == blob {print}' "$file" > "$kept"
fi
# Proxmoxではこのファイルがリンクのため、置き換えずに中身だけを書き換える
cat "$kept" > "$file"
for old in "$ROOT_SSH"/id_*; do
    [ -e "$old" ] || continue
    if [ "$NATIVE_ROOT" = yes ] && { [ "$old" = "$ROOT_SSH/id_rsa" ] || [ "$old" = "$ROOT_SSH/id_rsa.pub" ]; }; then continue; fi
    rm -f -- "$old"
done
"""

# control-planeの管理ユーザーで実行する。以後の自動構築で使う鍵を作り、確認済みの接続先を引き継ぐ
RECEIVE = r"""
set -eu
umask 077
test ! -L "$HOME/.ssh"
[ -d "$HOME/.ssh" ] || mkdir -m 700 "$HOME/.ssh"
[ -f "$HOME/.ssh/id_ed25519" ] || ssh-keygen -q -t ed25519 -N '' -C linux-setup-control-plane -f "$HOME/.ssh/id_ed25519"
printf '%s\n' "$KNOWN_HOSTS" > "$HOME/.ssh/known_hosts"
echo "PUBLIC $(cat "$HOME/.ssh/id_ed25519.pub")"
"""

# 各サーバーの管理ユーザーで実行する。
ADD_KEY = r"""
set -eu
grep -qxF "$NEW_KEY" "$HOME/.ssh/authorized_keys" || printf '%s\n' "$NEW_KEY" >> "$HOME/.ssh/authorized_keys"
"""

# control-planeから各サーバーへ、固定した接続先だけを使って接続できることを確かめる
VERIFY = r"""
ssh -n -F /dev/null -i "$HOME/.ssh/id_ed25519" -o IdentitiesOnly=yes -o BatchMode=yes -o ConnectTimeout=10 \
    -o StrictHostKeyChecking=yes -o UserKnownHostsFile="$HOME/.ssh/known_hosts" -o GlobalKnownHostsFile=/dev/null "$TARGET" true
"""

# 引き継ぎ前の公開鍵だけを消す。
REMOVE_KEY = r"""
set -eu
umask 077
cd "$HOME/.ssh"
grep -vxF "$SETUP_KEY" authorized_keys > authorized_keys.new
test -s authorized_keys.new
mv -f authorized_keys.new authorized_keys
"""


######################################################################################################################################################
# SetupErrorクラス
# 作業者に表示できるエラーを表す。
######################################################################################################################################################
class SetupError(Exception):
    pass


######################################################################################################################################################
# with_values 関数
# 値をコマンド引数に載せず、標準入力で渡すスクリプトに埋め込む。
######################################################################################################################################################
def with_values(script, **values):
    return ''.join(f'{name}={shlex.quote(value)}\n' for name, value in values.items()) + script


######################################################################################################################################################
# load_hosts 関数
# 共通値とnode個別値から接続先を作り、未記入・不正な名前/IP・保護対象・重複を拒否する。
# @param  settings           : 接続設定
# @param  groups             : 対象にするnodeグループ
# @return 値                  : 正規化したホスト設定の一覧
######################################################################################################################################################
def load_hosts(settings, groups):
    from security.security_settings import removed_item
    message = removed_item(settings)
    if message:
        raise SetupError(message)
    protected = (settings.get('safety') or {}).get('protected_hosts')
    if not isinstance(protected, list):
        raise SetupError('safety.protected_hosts が未設定です。対象がなければ [] を指定してください')
    refused = {str(item.get(key)) for item in protected for key in ('name', 'ip') if item.get(key)}
    hosts = []
    for group in groups:
        for node in (settings.get('nodes') or {}).get(group) or []:
            user = str(node.get('username') or settings.get('username') or '')
            host = {
                'name': str(node.get('name') or user), 'ip': str(node.get('ip') or ''), 'user': user,
                'password': str(node.get('password') or settings.get('password') or ''),
                'root_password': str(node.get('root_password') or ''),
            }
            for key in ('name', 'ip', 'user', 'password'):
                if not host[key] or PLACEHOLDER in host[key]:
                    raise SetupError(f'nodes.{group} に未記入の項目があります: {key}')
            # 初回のroot認証だけnodeの値を補い、鍵専用の機器には渡さない。
            if host['name'] in {f'pve-0{i}' for i in range(1, 6)}:
                if not host['root_password'] or PLACEHOLDER in host['root_password']:
                    host['root_password'] = host['password']
            elif PLACEHOLDER in host['root_password']:
                host['root_password'] = ''
            if not re.fullmatch(r'[a-z0-9][a-z0-9-]*', host['name']):
                raise SetupError('サーバー名に使えない文字があります')
            if not re.fullmatch(r'[a-z_][a-z0-9_-]{0,31}', user) or user == 'root':
                raise SetupError('管理ユーザー名が正しくありません')
            if user != host['name']:
                raise SetupError('管理ユーザー名はサーバー名と同じにしてください')
            try:
                host['ip'] = str(ipaddress.IPv4Address(host['ip']))
            except ValueError as error:
                raise SetupError('nodes のIPアドレスが正しくありません') from error
            if any('\n' in host[key] or '\r' in host[key] for key in ('password', 'root_password')):
                raise SetupError('パスワードに改行は使えません')
            if host['ip'] in refused or host['name'] in refused:
                raise SetupError(f'操作禁止の機器です: {host["name"]}')
            hosts.append(host)
    names = [host['name'] for host in hosts]
    if len(set(names)) != len(names):
        raise SetupError('サーバー名が重複しています')
    if len({host['ip'] for host in hosts}) != len(hosts):
        raise SetupError('IPアドレスが重複しています')
    return hosts


######################################################################################################################################################
# cron_progress 関数
# SSHの両出力を回収し、旧ジョブの待ち時間だけをその場で表示する。
######################################################################################################################################################
def cron_progress(args, text, env):
    from concurrent.futures import ThreadPoolExecutor
    with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, encoding='utf-8', env=env) as child:
        lines = []

        ##############################################################################################################################################
        # progress 関数
        # 外部出力は固定文と秒数の両方が一致する行に限る。
        ##############################################################################################################################################
        def progress():
            for line in child.stdout:
                lines.append(line)
                if re.fullmatch(r'既存ジョブの終了を待っています（残り最大[0-9]{1,4}秒）\n', line):
                    print(line, end='', flush=True)
        with ThreadPoolExecutor(2) as pool:
            output = pool.submit(progress)
            errors = pool.submit(child.stderr.read)
            try:
                with child.stdin:
                    child.stdin.write(text)
                child.wait(timeout=3600)
            except BaseException:
                child.kill()
                child.wait()
                raise
            output.result()
            return subprocess.CompletedProcess(args, child.returncode, ''.join(lines), errors.result())


######################################################################################################################################################
# askpass_environment 関数
# 専用の子プロセスだけに認証値を渡し、補助ファイルには固定の手順だけを書く。
######################################################################################################################################################
def askpass_environment(folder, password):
    helper = folder / 'askpass'
    descriptor = os.open(helper, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o700)
    with os.fdopen(descriptor, 'w', encoding='utf-8', newline='\n') as output:
        output.write('#!/bin/sh\nprintf "%s\\n" "$LINUX_SSH_PASSWORD"\n')
    return dict(os.environ, SSH_ASKPASS=helper.as_posix(), SSH_ASKPASS_REQUIRE='force', DISPLAY='none', LINUX_SSH_PASSWORD=password)


######################################################################################################################################################
# Connectionクラス
# 状態フォルダ内のファイルだけを使い、SSHでスクリプトを実行する。
######################################################################################################################################################
class Connection:
    ##################################################################################################################################################
    # __init__メソッド
    # 専用の状態フォルダに鍵と接続先記録を割り当てる。
    # @param  self               : self
    # @param  state              : 状態保存先
    # @param  strict             : 未登録host keyも拒否するか
    # @return なし
    # @note   初回だけaccept-new、引き継ぎ後はstrictで照合する。
    ##################################################################################################################################################
    def __init__(self, state, strict=False):
        self.state = state
        self.strict = strict
        self.setup_key = state / 'setup-key'
        self.known_hosts = state / 'known_hosts'

    ##################################################################################################################################################
    # ensure_setup_keyメソッド
    # 状態フォルダに初回構築専用の鍵を必要時だけ作成する。
    # @param  self               : self
    # @return 値                  : この構築に使う公開鍵の1行。既存の個人鍵を参照しない
    ##################################################################################################################################################
    def ensure_setup_key(self):
        self.state.mkdir(mode=0o700, parents=True, exist_ok=True)
        if not self.setup_key.exists():
            subprocess.run(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-C', 'linux-setup', '-f', str(self.setup_key)], check=True)
        return Path(f'{self.setup_key}.pub').read_text(encoding='utf-8').strip()

    ##################################################################################################################################################
    # _runメソッド
    # SSH設定ファイルとagentを使わず、指定の認証とhost key方針でスクリプトを実行する。
    # @param  self               : self
    # @param  host               : 接続先サーバーの設定
    # @param  user               : 接続に使うOSユーザー名
    # @param  options            : 認証option
    # @param  command            : リモート入口
    # @param  text               : 標準入力
    # @param  env                : 必要な環境変数
    # @return 値                  : 出力を捕捉したプロセス結果。出力はここで表示しない
    ##################################################################################################################################################
    def _run(self, host, user, options, command, text, env=None):
        args = [
            'ssh', '-F', '/dev/null', '-T', '-o', 'IdentityAgent=none', '-o', 'IdentitiesOnly=yes', '-o', 'ConnectTimeout=10',
            '-o', 'NumberOfPasswordPrompts=1', '-o', f'UserKnownHostsFile={self.known_hosts}', '-o', 'GlobalKnownHostsFile=/dev/null',
            '-o', 'StrictHostKeyChecking=yes' if self.strict else 'StrictHostKeyChecking=accept-new', *options, f'{user}@{host["ip"]}', command
        ]
        if host['name'].startswith('ubuntu-'):
            args[1:1] = ['-o', 'HostKeyAlgorithms=ssh-ed25519', '-o', 'HashKnownHosts=no']
        if 'python3 /var/lib/linux-setup-baseline/runtime.py quiesce-cron\n' in text:
            return cron_progress(args, text, env)
        return subprocess.run(args, input=text, capture_output=True, text=True, encoding='utf-8', timeout=3600, env=env, check=False)

    ##################################################################################################################################################
    # with_keyメソッド
    # 専用鍵で接続し、引き継ぎ途中の認証失敗時だけ今回生成した保存済みログイン鍵で再試行する。
    # @param  self               : self
    # @param  host               : 接続先
    # @param  script             : 標準入力
    # @param  key                : 明示する専用鍵
    # @param  user               : 接続ユーザー
    # @param  command            : 実行入口
    # @return 値 : SSHの実行結果。過去の作業鍵やssh-agentには切り替えない
    ##################################################################################################################################################
    def with_key(self, host, script, key=None, user=None, command='bash -s'):
        options = ['-i', str(key or self.setup_key), '-o', 'BatchMode=yes', '-o', 'PreferredAuthentications=publickey']
        result = self._run(host, user or host['user'], options, command, script)
        # 引き継ぎ直後にプロセスが止まった場合も、今回作った接続用鍵で再開する。
        # 既存の個人鍵・ssh-agent・以前の作業用鍵は参照しない。
        login = self.state / 'login-keys' / host['name'] / 'id_ed25519'
        if result.returncode == 255 and key is None and user is None and login.is_file():
            options[1] = str(login)
            result = self._run(host, host['user'], options, command, script)
        return result

    ##################################################################################################################################################
    # with_root_passwordメソッド
    # 初回だけrootのパスワード認証を使い、認証値をファイルに保存せずaskpassへ渡す。
    # @param  self               : self
    # @param  host               : root認証を含む接続先
    # @param  script             : 初回準備の本文
    # @return 値                  : SSH実行結果。一時ファイルは処理終了時に消す
    ##################################################################################################################################################
    def with_root_password(self, host, script):
        with tempfile.TemporaryDirectory(dir=self.state) as work:
            env = askpass_environment(Path(work), host['root_password'])
            options = ['-o', 'PreferredAuthentications=password', '-o', 'PubkeyAuthentication=no']
            return self._run(host, 'root', options, 'bash -s', script, env)

    ##################################################################################################################################################
    # with_sudoメソッド
    # パスワード不要のsudoを先に試し、必要な場合だけ認証を標準入力の先頭へ付ける。
    # @param  self               : self
    # @param  host               : 接続先とsudo認証
    # @param  script             : rootで動かす本文
    # @return 値 : SSH実行結果。認証値がシェル本文として解釈されないよう経路を分ける
    ##################################################################################################################################################
    def with_sudo(self, host, script):
        # パスワード不要の設定では、パスワードがコマンドとして読まれないように送らない。
        if self.with_key(host, 'sudo -kn true\n').returncode == 0:
            return self.with_key(host, script, command='sudo -n bash -s')
        return self.with_key(host, host['password'] + '\n' + script, command="sudo -k -S -p '' bash -s")


######################################################################################################################################################
# send_frame 関数
# Web shellへ送るバイナリフレームにクライアント側のmaskと長さを付ける。
# @param  sock               : 接続済みsocket
# @param  data               : フレーム内容のバイト列
# @return なし
######################################################################################################################################################
def send_frame(sock, data):
    mask = os.urandom(4)
    length = bytes([0x80 | len(data)]) if len(data) < 126 else b'\xfe' + struct.pack('>H', len(data))
    sock.sendall(b'\x82' + length + mask + bytes(value ^ mask[index % 4] for index, value in enumerate(data)))


######################################################################################################################################################
# receive_exact 関数
# 指定したバイト数がそろうまでsocketから読み、途中の切断を失敗にする。
# @param  sock               : 接続済みsocket
# @param  size               : 必要なバイト数
# @return 値                  : 読み出したバイト列
######################################################################################################################################################
def receive_exact(sock, size):
    data = b''
    while len(data) < size:
        part = sock.recv(size - len(data))
        if not part:
            raise SetupError('管理画面との接続が切れました')
        data += part
    return data


######################################################################################################################################################
# receive_frame 関数
# WebSocketの長さを読み、データフレームを取り出して接続終了フレームを検出する。
# @param  sock               : 接続済みsocket
# @return 値                  : データのバイト列。データ以外の制御フレームでは空
######################################################################################################################################################
def receive_frame(sock):
    first, second = receive_exact(sock, 2)
    size = second & 0x7f
    if size == 126:
        size = struct.unpack('>H', receive_exact(sock, 2))[0]
    elif size == 127:
        size = struct.unpack('>Q', receive_exact(sock, 8))[0]
    data = receive_exact(sock, size)
    if first & 0x0f == 8:
        raise SetupError('管理画面が接続を終了しました')
    return data if first & 0x0f in (0, 1, 2) else b''


######################################################################################################################################################
# stdin_script 関数
# 本文を短い行で標準入力へ渡し、受信した全体を照合してから実行する。
######################################################################################################################################################
def stdin_script(command, sudo=False):
    payload = base64.b64encode(command.encode()).decode()
    digest = hashlib.sha256(command.encode()).hexdigest()
    executor = (
        'import base64,hashlib,subprocess,sys; '
        'data=base64.b64decode(sys.stdin.read()); '
        'valid=hashlib.sha256(data).hexdigest()==' + repr(digest) + '; '
        'r=subprocess.run(["bash","-s"],input=data,capture_output=True) if valid else None; '
        'messages={b"REGISTRATION_SUDO_FAILED":"pve-06: 一時sudo許可を利用できません",b"REGISTRATION_CLEANUP_FAILED":"pve-06: 一時sudo許可の削除にも失敗しました"}; '
        '[print(message,file=sys.stderr) for marker,message in messages.items() if r is not None and marker in r.stderr]; '
        'ok=valid and r.returncode==0; '
        'print("RESULT-"+str(42 if ok else 48),flush=True); sys.exit(0 if ok else 1)'
    )
    lines = '\n'.join(payload[start:start + 768] for start in range(0, len(payload), 768))
    return ('sudo ' if sudo else '') + 'python3 -c ' + shlex.quote(executor) + " <<'LINUX_SHELL_INPUT'\n" + lines + '\nLINUX_SHELL_INPUT\n'


######################################################################################################################################################
# terminal_run 関数
# ProxmoxのWebシェルにコマンドを一つ入力し、結果を待つ。
######################################################################################################################################################
def terminal_run(sock, login, command, timeout=40):
    send_frame(sock, login.encode())
    output, sent, deadline = b'', False, time.monotonic() + timeout
    while time.monotonic() < deadline:
        output = (output + receive_frame(sock))[-20000:]
        if not sent and re.search(rb'[#$] (?:\x1b\[[0-9;?]*[a-zA-Z])*$', output):
            # 画面に出る入力文字と区別するため、結果は計算後の値で判定する。
            if '\n' in command or len(command.encode()) > 1024:
                typed = stdin_script(command).encode()
            else:
                typed = f'{command} && echo RESULT-$((6*7)) || echo RESULT-$((6*8))\n'.encode()
            for start in range(0, len(typed), 100):
                part = typed[start:start + 100]
                send_frame(sock, b'0:%d:%s' % (len(part), part))
            output, sent = b'', True
        if b'RESULT-42' in output:
            return
        if b'RESULT-48' in output:
            break
    raise SetupError('管理画面から公開鍵を登録できませんでした')


######################################################################################################################################################
# baseline_command 関数
# 鍵や共通設定を変える前に、物理機の元の状態をroot専用で保存する。
# @param  host               : 物理機の名前と管理ユーザー
# @return 値                  : 記録用のコマンド。VMでは空文字列
######################################################################################################################################################
def baseline_command(host):
    if host['name'] not in {f'pve-0{index}' for index in range(1, 7)}:
        return ''
    source = (ROOT / 'platforms/setup/teardown/host_baseline.py').read_text(encoding='utf-8')
    encoded = base64.b64encode(source.encode()).decode()
    program = (
        'import base64; from pathlib import Path; '
        'source=base64.b64decode(' + repr(encoded) + ').decode(); '
        'scope={"__name__":"host_baseline"}; exec(compile(source,"host_baseline.py","exec"),scope); '
        'scope["capture"](' + repr(host['user']) + '); '
        'file=scope["STATE"] / "runtime.py"; '
        'file.write_text(source,encoding="utf-8"); file.chmod(0o600)'
    )
    return 'set -eu\npython3 -c ' + shlex.quote(program) + '\n'


######################################################################################################################################################
# web_shell_context 関数
# 信頼する初回LANで得た証明書に固定し、認証時にはIPと有効期限も照合する。
######################################################################################################################################################
def web_shell_context(host):
    certificate = ssl.get_server_certificate((host['ip'], 8006), timeout=20)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.minimum_version = ssl.TLSVersion.TLSv1_2
    context.verify_flags |= ssl.VERIFY_X509_PARTIAL_CHAIN
    context.load_verify_locations(cadata=certificate)
    return context


######################################################################################################################################################
# register_by_web_shell 関数
# SSHのパスワードを拒む機器で、公開鍵の登録または復旧を管理Shellから行う。
######################################################################################################################################################
def register_by_web_shell(host, public_key, command=None):
    context = web_shell_context(host)

    ##################################################################################################################################################
    # request 関数
    # 初回Proxmox APIへform形式で要求し、成功したdataだけを返して接続を閉じる。
    # @param  method             : HTTPメソッド
    # @param  path               : API基点からの要求パス
    # @param  fields             : formの値
    # @param  headers            : 認証ヘッダー
    # @return 値                  : JSONのdata。応答不正では秘密の本文を表示しない
    ##################################################################################################################################################
    def request(method, path, fields=None, headers=None):
        client = http.client.HTTPSConnection(host['ip'], 8006, timeout=20, context=context)
        try:
            sent = dict(headers or {})
            if method == 'POST':
                sent['Content-Type'] = 'application/x-www-form-urlencoded'
            client.request(method, '/api2/json' + path, urllib.parse.urlencode(fields or {}), sent)
            response = client.getresponse()
            body = response.read()
            if response.status != 200:
                raise SetupError(f'{host["name"]}: 管理画面の応答が正常ではありません（{path} {response.status}）')
            return json.loads(body)['data']
        finally:
            client.close()

    session = request('POST', '/access/ticket', {'username': 'root@pam', 'password': host['root_password']})
    if not session.get('CSRFPreventionToken'):
        raise SetupError(f'{host["name"]}: rootに2段階認証が設定されているため、自動登録できません')
    headers = {'Cookie': 'PVEAuthCookie=' + urllib.parse.quote(session['ticket'], safe=''), 'CSRFPreventionToken': session['CSRFPreventionToken']}
    if host['name'] not in [node['node'] for node in request('GET', '/nodes', headers=headers)]:
        raise SetupError(f'{host["name"]}: 接続先のサーバー名が一致しません')
    base = f'/nodes/{host["name"]}'
    shell = request('POST', base + '/termproxy', headers=headers)
    query = urllib.parse.urlencode({'port': shell['port'], 'vncticket': shell['ticket']})
    with socket.create_connection((host['ip'], 8006), timeout=20) as plain, context.wrap_socket(plain, server_hostname=host['ip']) as sock:
        sock.sendall(
            (
                f'GET /api2/json{base}/vncwebsocket?{query} HTTP/1.1\r\nHost: {host["ip"]}:8006\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n'
                f'Sec-WebSocket-Version: 13\r\nSec-WebSocket-Key: {base64.b64encode(os.urandom(16)).decode()}\r\nSec-WebSocket-Protocol: binary\r\n'
                f'Cookie: {headers["Cookie"]}\r\n\r\n'
            ).encode()
        )
        reply = b''
        while not reply.endswith(b'\r\n\r\n'):
            reply += receive_exact(sock, 1)
        if b' 101 ' not in reply.split(b'\r\n')[0]:
            raise SetupError(f'{host["name"]}: 管理画面のShellを開けませんでした')
        sock.settimeout(900 if command is not None else 120)
        terminal_run(
            sock, f'{shell["user"]}:{shell["ticket"]}\n',
            command if command is not None else baseline_command(host) + f"mkdir -p -m 700 /root/.ssh && echo '{public_key}' >> /root/.ssh/authorized_keys",
            timeout=3600 if command is not None else 120
        )


# 一時許可は署名を検証する固定の登録処理に限る。
REGISTRATION = '/run/linux-setup-registration-data'
REGISTER_ONCE = r"""
test "$(hostname -s)" = pve-06
id pve-06 >/dev/null 2>&1 || useradd --create-home --shell /bin/bash pve-06
""" + INSTALL + r"""
umask 077
dir=/run/linux-setup-registration-data
test ! -L "$dir"
install -d -m 755 -o root -g root "$dir"
cd "$dir"
file=/etc/sudoers.d/linux-setup-key-registration
if test -L "$file"; then
    test "$(readlink "$file")" = /run/linux-setup-key-registration
    rm -f "$file"
fi
test ! -e "$file"
printf 'setup %s\n' "$SETUP_KEY" > allowed
printf '%s\n' "$SETUP_KEY" > key
cat > register <<'REGISTER'
import base64, fcntl, json, os, re, signal, subprocess, sys, time
from pathlib import Path
signal.alarm(30)
os.chdir('/run/linux-setup-registration-data')
os.environ.clear()
os.environ['PATH'] = '/usr/sbin:/usr/bin:/sbin:/bin'
lock = open('nonce')
fcntl.flock(lock, fcntl.LOCK_EX)
nonce = lock.read().strip()
data, signature = json.loads(sys.stdin.buffer.readline(16384))
if not data.startswith(nonce + '\n') or not re.fullmatch('[a-f0-9]{32}', nonce):
    sys.exit(1)
password = data.split('\n', 1)[1]
if not password or any(c in password for c in '\n\r\0'):
    sys.exit(1)
Path('signature').write_bytes(base64.b64decode(signature, validate=True))
subprocess.run(['ssh-keygen','-Y','verify','-f','allowed','-I','setup','-n','linux-registration','-s','signature'], input=data.encode(), check=True)
if time.monotonic() > float(Path('until').read_text()) or Path('nonce').read_text().strip() != nonce:
    sys.exit(1)
Path('/etc/sudoers.d/linux-setup-key-registration').unlink()
Path('/run/linux-setup-key-registration').unlink()
Path('nonce').unlink()
install = ['runuser','-u','pve-06','--','/usr/bin/python3','-I','-',Path('key').read_text().strip()]
previous = subprocess.run(install + ['replace'],input=Path('install').read_bytes(),check=True,stdout=subprocess.PIPE).stdout
try:
    subprocess.run(['usermod','-aG','sudo','pve-06'],check=True,timeout=8)
    subprocess.run(['chpasswd'],input=('pve-06:'+password+'\n').encode(),check=True,timeout=8)
except Exception:
    subprocess.run(install + ['restore'],input=Path('install').read_bytes(),env=dict(os.environ, PREVIOUS=base64.b64encode(previous).decode()),check=True)
    raise
subprocess.run(['/usr/bin/python3','-I','/var/lib/linux-setup-baseline/runtime.py','checkpoint'],check=True)
REGISTER
cat > install <<'PUBLIC_KEY'
""" + REGISTER + r"""PUBLIC_KEY
rm -f nonce
python3 -I -c 'import secrets,time;print(secrets.token_hex(16));open("until","w").write(str(time.monotonic()+120))' > nonce
chmod 644 nonce
rule='pve-06 ALL=(root) NOPASSWD: /usr/bin/python3 -I /run/linux-setup-registration-data/register'
file=/etc/sudoers.d/linux-setup-key-registration
trap 'rc=$?; if test "$rc" -ne 0; then rm -f "$file" /run/linux-setup-key-registration || echo REGISTRATION_CLEANUP_FAILED >&2; fi; exit "$rc"' EXIT
test ! -L /run/linux-setup-key-registration
printf '%s\n' "$rule" > /run/linux-setup-key-registration
chmod 440 /run/linux-setup-key-registration
visudo -cf /run/linux-setup-key-registration >/dev/null
systemd-run --quiet --on-active=120s /bin/sh -c 'cd /run/linux-setup-registration-data && test "$(cat nonce)" = "$1" && rm -f /etc/sudoers.d/linux-setup-key-registration /run/linux-setup-key-registration nonce' expire "$(cat nonce)"
ln -s /run/linux-setup-key-registration "$file"
runuser -u pve-06 -- sudo -n -l /usr/bin/python3 -I /run/linux-setup-registration-data/register >/dev/null || { echo REGISTRATION_SUDO_FAILED >&2; exit 1; }
"""


######################################################################################################################################################
# finish_registration 関数
# 専用鍵で接続できた時だけ今回の識別子と登録内容に署名する。
######################################################################################################################################################
def finish_registration(connection, host, identity):
    probe = connection.with_key(host, 'set -e\n' + identity + 'test -e /run/linux-setup-key-registration\ncat ' + REGISTRATION + '/nonce\n', key=connection.setup_key)
    if probe.returncode:
        return connection.with_sudo(host, 'test ! -L /etc/sudoers.d/linux-setup-key-registration\n').returncode == 0
    nonce = probe.stdout.strip()
    if not re.fullmatch('[a-f0-9]{32}', nonce):
        raise SetupError('登録用の識別子が違います')
    data = nonce + '\n' + host['password']
    signed = subprocess.run(['ssh-keygen', '-Y', 'sign', '-f', str(connection.setup_key), '-n', 'linux-registration'], input=data.encode(), capture_output=True, check=True)
    payload = json.dumps([data, base64.b64encode(signed.stdout).decode()]) + '\n'
    result = connection.with_key(host, payload, key=connection.setup_key, command='sudo -n /usr/bin/python3 -I ' + REGISTRATION + '/register')
    if result.returncode:
        failure = '登録に失敗しました（終了コード ' + str(result.returncode) + '）'
        cleared = connection.with_key(host, 'test ! -e /run/linux-setup-key-registration && test ! -L /etc/sudoers.d/linux-setup-key-registration\n', key=connection.setup_key)
        if cleared.returncode:
            failure += '。一時sudo許可の解除も未確認です'
        raise SetupError(failure + '。接続を残して同じ入口を再実行してください')
    check(connection.with_sudo(host, 'true\n'), host, '管理パスワードでのsudo確認')
    return True


######################################################################################################################################################
# paste_line 関数
# 鍵だけで入れるサーバーの既存セッションに貼る、専用公開鍵登録の標準入力ブロックを作る。
# @param  public_key         : 登録する公開鍵
# @param  host               : 鍵だけで入る物理機。省略時は現在のユーザー
# @return 値                  : 変更前の記録と、一時的な鍵の登録を行うコマンド
######################################################################################################################################################
def paste_line(public_key, host=None):
    if host and host['name'] == 'pve-06':
        if not re.fullmatch(r'ssh-ed25519 [A-Za-z0-9+/=]+(?: linux-setup)?', public_key):
            raise SetupError('登録用の公開鍵が不正です')
        prepare = baseline_command(host) + with_values(REGISTER_ONCE, TARGET_USER='pve-06', SETUP_KEY=public_key)
        return stdin_script(prepare, sudo=True)
    return f"(test -d ~/.ssh || mkdir -m 700 ~/.ssh) && echo '{public_key}' >> ~/.ssh/authorized_keys && chmod 600 ~/.ssh/authorized_keys"


######################################################################################################################################################
# check 関数
# SSHの失敗を固定の操作名と終了コードだけで伝え、リモートの秘密の出力を表示しない。
# @param  result             : SSH結果
# @param  host               : 対象名
# @param  action             : 操作の説明
# @return 値                  : 成功時の標準出力。失敗時はSetupError
######################################################################################################################################################
def check(result, host, action):
    if result.returncode:
        # 秘密情報を含む可能性があるため、サーバーからの出力は表示しない。
        raise SetupError(f'{host["name"]}: {action}に失敗しました（終了コード {result.returncode}）')
    return result.stdout


######################################################################################################################################################
# enter 関数
# ログインできる人による鍵登録が必要な場合はFalseを返す。
######################################################################################################################################################
def enter(connection, host, public_key):
    identity = with_values('test "$(hostname -s)" = "$EXPECTED_HOST"\n', EXPECTED_HOST=host['name'])
    if connection.with_key(host, identity).returncode == 0:
        if host['name'] == 'pve-06' and not finish_registration(connection, host, identity):
            return False
        if host['name'].startswith('pve-'):
            check(connection.with_sudo(host, 'set -eu\ntest -f /var/lib/linux-setup-baseline/before.json\n'), host, '変更前の記録の確認')
        return True
    if host['name'] == 'pve-06' or not host['root_password']:
        return False
    script = baseline_command(host) + with_values(PREPARE, EXPECTED_HOST=host['name'], TARGET_USER=host['user'], TARGET_PASSWORD=host['password'], SETUP_KEY=public_key)
    if host['name'] in ('pve-04', 'pve-05'):
        register_by_web_shell(host, public_key)
        result = connection.with_key(host, script, user='root')
    else:
        result = connection.with_root_password(host, script)
    if result.returncode == 255 and 'Permission denied (publickey)' in result.stderr:
        if connection.with_key(host, 'true\n', user='root').returncode:
            register_by_web_shell(host, public_key)
        result = connection.with_key(host, script, user='root')
    check(result, host, '管理ユーザーの準備')
    check(connection.with_key(host, 'true\n'), host, 'setup.sh専用の鍵での接続')
    return True


######################################################################################################################################################
# replace_keys 関数
# 各サーバー内で新しい鍵を生成し、その鍵とsudoの確認後に古い.ssh内容を破棄する。
# @param  connection         : 専用接続窓口
# @param  host               : 鍵を作り直すサーバーの接続設定
# @param  public_key         : 初回構築中に残す公開鍵
# @return 値 : 破棄した相対ファイル名の一覧。完了済みなら保存鍵で接続確認して空一覧
######################################################################################################################################################
def replace_keys(connection, host, public_key):
    folder = connection.state / 'login-keys' / host['name']
    done = connection.state / 'done' / host['name']
    if done.exists():
        check(connection.with_key(host, 'true\n', key=folder / 'id_ed25519'), host, '保存済みの新しい鍵での接続')
        return []
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    output = check(connection.with_key(host, with_values(CREATE, KEY_NAME=host['name'])), host, '新しい鍵の作成')
    fields = dict(line.split(' ', 1) for line in output.splitlines() if line.startswith(('PRIVATE ', 'PUBLIC ')))
    login_key = folder / 'id_ed25519'
    login_key.unlink(missing_ok=True)
    login_key.touch(mode=0o600)
    login_key.write_bytes(base64.b64decode(fields['PRIVATE']))
    (folder / 'id_ed25519.pub').write_text(fields['PUBLIC'] + '\n', encoding='utf-8')
    # ここで接続できなければ停止する。古い鍵は残っているため、締め出されない。
    check(connection.with_key(host, 'true\n', key=login_key), host, '新しい鍵での接続')
    check(connection.with_sudo(host, 'true\n'), host, 'sudoの確認')
    output = check(connection.with_key(host, with_values(DISCARD, SETUP_KEY=public_key, LOGIN_KEY=fields['PUBLIC'])), host, '古い鍵の破棄')
    check(connection.with_sudo(host, with_values(DISCARD_ROOT, ROOT_SSH='/root/.ssh', NATIVE_ROOT='yes' if host['name'] in {f'pve-0{n}' for n in range(1, 6)} else 'no')), host, 'rootの古い鍵の破棄')
    check(connection.with_key(host, 'true\n', key=login_key), host, '破棄後の新しい鍵での接続')
    check(connection.with_key(host, 'true\n'), host, '破棄後のsetup.sh専用の鍵での接続')
    done.parent.mkdir(mode=0o700, exist_ok=True)
    done.touch()
    return [line.split(' ', 1)[1] for line in output.splitlines() if line.startswith('DISCARDED ')]


######################################################################################################################################################
# confirm_key_deletions 関数
# 未承認のホスト一覧を示し、古い鍵の破棄に対する対話の承認をホスト別に保存する。
# @param  connection         : 承認印の保存先を持つ接続窓口
# @param  hosts              : 対象一覧
# @return なし
# @note   確認なしでは破棄を進めない。
######################################################################################################################################################
def confirm_key_deletions(connection, hosts):
    approved = connection.state / 'approved-key-replacement'
    pending = [host for host in hosts if not (connection.state / 'done' / host['name']).exists() and not (approved / host['name']).exists()]
    if pending:
        print('古いSSH鍵を破棄する対象: ' + '、'.join(host['name'] for host in pending))
        if not sys.stdin.isatty() or input('新しい鍵の接続確認後に古い鍵を破棄してよければ replace と入力してください: ') != 'replace':
            raise SetupError('古いSSH鍵は破棄していません')
        approved.mkdir(mode=0o700, parents=True, exist_ok=True)
        for host in pending:
            (approved / host['name']).touch(mode=0o600)


######################################################################################################################################################
# run 関数
# 鍵破棄の承認後に接続準備と鍵交換を進め、貼付が必要なホストをまとめて案内する。
# @param  connection         : 専用接続窓口
# @param  hosts              : 対象一覧
# @return 値                  : 全完了0、公開鍵貼付待ち3。引き継ぎ済みなら再交換しない
######################################################################################################################################################
def run(connection, hosts):
    if (connection.state / 'handed-over').exists():
        raise SetupError('鍵はcontrol-planeへ引き継ぎ済みです。以後の構築と運用はcontrol-planeで行ってください')
    public_key = connection.ensure_setup_key()
    confirm_key_deletions(connection, hosts)
    waiting = [host for host in hosts if not enter(connection, host, public_key)]
    for host in hosts:
        if host not in waiting:
            discarded = replace_keys(connection, host, public_key)
            print(f'{host["name"]}: 新しい鍵を登録済み（破棄したファイル {len(discarded)}件）')
    if waiting:
        print('\n次のサーバーは鍵でしか接続できません。作業PCにある既存の鍵を公開鍵の登録にだけ1回使い、次のブロック全体を接続した端末へ貼り付けて実行してから再実行してください。秘密鍵はPCから出しません。')
        print('対象: ' + '、'.join(host['name'] for host in waiting))
        for host in waiting:
            print(paste_line(public_key, host))
    return 3 if waiting else 0


######################################################################################################################################################
# hand_over 関数
# 制御ノードに専用鍵を渡し、全接続先から初回構築用の鍵を取り除く。
######################################################################################################################################################
def hand_over(connection, control_plane, hosts):
    if (connection.state / 'handed-over').exists():
        return
    old_key = connection.ensure_setup_key()
    moved = connection.state / 'moved'
    moved.mkdir(mode=0o700, exist_ok=True)
    remaining = [host for host in hosts if not (moved / host['name']).exists()]
    if remaining:
        script = with_values(RECEIVE, KNOWN_HOSTS=connection.known_hosts.read_text(encoding='utf-8').strip())
        output = check(connection.with_key(control_plane, script), control_plane, '自動構築用の鍵の作成')
        new_key = next(line.split(' ', 1)[1] for line in output.splitlines() if line.startswith('PUBLIC '))
        for host in remaining:
            check(connection.with_key(host, with_values(ADD_KEY, NEW_KEY=new_key)), host, '自動構築用の公開鍵の登録')
        for host in remaining:
            check(connection.with_key(control_plane, with_values(VERIFY, TARGET=f'{host["user"]}@{host["ip"]}')), host, 'control-planeからの接続')
        # control-planeを最後にし、途中で止まっても再実行できるようにする。
        for host in sorted(remaining, key=lambda item: item['name'] == control_plane['name']):
            check(connection.with_key(host, with_values(REMOVE_KEY, SETUP_KEY=old_key)), host, '引き継ぎ前の公開鍵の削除')
            (moved / host['name']).touch()
    from confirmation.recovery.confirmation_handover import verify as verify_handover
    verify_handover(connection, hosts, control_plane)
    connection.setup_key.unlink(missing_ok=True)
    Path(f'{connection.setup_key}.pub').unlink(missing_ok=True)
    (connection.state / 'handed-over').touch()
    print(f'{control_plane["name"]}: 自動構築用の鍵を引き継ぎました')


######################################################################################################################################################
# remove_saved 関数
# 全台の引き継ぎとPCへの保存・接続確認を対話で確かめ、サーバーに退避したログイン秘密鍵を消す。
# @param  connection         : 保存先の状態を持つ接続窓口
# @return なし
# @note   承認や引き継ぎが未完了なら削除しない。
######################################################################################################################################################
def remove_saved(connection):
    if not (connection.state / 'handed-over').exists():
        raise SetupError('全台の引き継ぎが終わるまで接続用の秘密鍵を削除できません')
    if not sys.stdin.isatty() or input('全9台の鍵をPCへ保存し接続を確認済みなら saved と入力してください: ') != 'saved':
        raise SetupError('秘密鍵は削除していません')
    keys = sorted((connection.state / 'login-keys').glob('*/id_ed25519'))
    for key in keys:
        key.unlink()
    print(f'PCへ保存済みの秘密鍵を、このサーバーから削除しました（{len(keys)}件）')


######################################################################################################################################################
# main 関数
# 引数で物理サーバー・VMと引き継ぎ・保存後の鍵削除を選び、秘密の詳細を出さず終了結果を返す。
# @return 値 : 成功0、貼付待ち3、失敗1。設定ファイルの他ユーザーへの読出しも拒否する
######################################################################################################################################################
def main():
    parser = argparse.ArgumentParser(description='全サーバーのSSH鍵を作り直す')
    parser.add_argument('settings')
    parser.add_argument(
        'action', nargs='?', default='physical', choices=['physical', 'vm', 'saved'],
        help='physical: 物理サーバー、vm: Kubernetes VMと引き継ぎ、saved: PCへ保存した秘密鍵をサーバーから削除'
    )
    args = parser.parse_args()
    try:
        connection = Connection(STATE_DIR)
        if args.action == 'saved':
            remove_saved(connection)
            return 0
        path = Path(args.settings)
        if path.stat().st_mode & 0o077:
            raise SetupError('settings_secret.yml をほかのユーザーが読める状態です。chmod 600 を実行してください')
        settings = yaml.safe_load(path.read_text(encoding='utf-8'))
        if args.action == 'physical':
            return run(connection, load_hosts(settings, ['proxmox']))
        hosts = load_hosts(settings, ['proxmox', 'control_plane', 'workers'])
        machines = load_hosts(settings, ['control_plane', 'workers'])
        # 引き継ぎ済みのVMには以前の鍵で入れないため、再実行時は飛ばす
        code = run(connection, [host for host in machines if not (connection.state / 'moved' / host['name']).exists()])
        if code == 0:
            hand_over(connection, machines[0], hosts)
        return code
    except SetupError as error:
        print(f'ERROR: {error}', file=sys.stderr)
    except (OSError, subprocess.SubprocessError, KeyError, ValueError) as error:
        # 例外の本文には設定値が含まれることがあるため、種類だけを表示する。
        print(f'ERROR: SSH鍵の作り直しを中断しました（{type(error).__name__}）', file=sys.stderr)
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
