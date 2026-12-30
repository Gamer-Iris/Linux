######################################################################################################################################################
# ファイル   : confirmation_game_status.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""ゲームの状態照会と認証要求を、一時Podから読み取る。"""
import json
import socket
import struct
import time
import uuid
import urllib.request


######################################################################################################################################################
# varint 関数
# Minecraftの可変長整数を符号なしで書く。
######################################################################################################################################################
def varint(value):
    data = bytearray()
    while True:
        part = value & 127
        value >>= 7
        data.append(part | (128 if value else 0))
        if not value:
            return bytes(data)


######################################################################################################################################################
# read_exact 関数
# 切断と過大な応答を拒否する。
######################################################################################################################################################
def read_exact(stream, size):
    if not 0 <= size <= 1048576:
        raise ValueError('応答サイズが不正です')
    content = b''
    while len(content) < size:
        part = stream.recv(size - len(content))
        if not part:
            raise ValueError('応答が途中で終了しました')
        content += part
    return content


######################################################################################################################################################
# read_varint 関数
# 五バイトを超える可変長整数を拒否する。
######################################################################################################################################################
def read_varint(stream):
    value = 0
    for index in range(5):
        byte = read_exact(stream, 1)[0]
        value |= (byte & 127) << (index * 7)
        if byte < 128:
            return value
    raise ValueError('応答の整数が不正です')


######################################################################################################################################################
# packet 関数
# 宛先や応答を記録せず一つの要求を送る。
######################################################################################################################################################
def packet(stream, number, body=b''):
    payload = varint(number) + body
    stream.sendall(varint(len(payload)) + payload)


######################################################################################################################################################
# handshake 関数
# 版を固定して状態照会またはログインを開始する。
######################################################################################################################################################
def handshake(stream, host, port, state, protocol):
    address = host.encode()
    packet(stream, 0, varint(protocol) + varint(len(address)) + address + struct.pack('>H', port) + varint(state))


######################################################################################################################################################
# java_status 関数
# 応答のprotocol番号を確かめる。
######################################################################################################################################################
def java_status(host, port, protocol, timeout=10):
    import io
    with socket.create_connection((host, port), timeout=timeout) as stream:
        handshake(stream, host, port, 1, protocol)
        packet(stream, 0)
        size = read_varint(stream)
        body = io.BytesIO(read_exact(stream, size))
        body.recv = body.read
        if read_varint(body) != 0:
            return False
        value = json.loads(read_exact(body, read_varint(body)))
        return value['version']['protocol'] == protocol


######################################################################################################################################################
# java_authentication_required 関数
# 認証の要求を確認する。拒否完了とは区別して返す。
######################################################################################################################################################
def java_authentication_required(host, port, protocol):
    import io
    with socket.create_connection((host, port), timeout=10) as stream:
        handshake(stream, host, port, 2, protocol)
        name = ('test_' + uuid.uuid4().hex[:10]).encode()
        packet(stream, 0, varint(len(name)) + name + uuid.uuid4().bytes)
        body = io.BytesIO(read_exact(stream, read_varint(stream)))
        body.recv = body.read
        # 暗号化要求は未認証の入場を認めていない証拠だが、切断完了の証拠ではない。
        return read_varint(body) == 1


######################################################################################################################################################
# bedrock_status 関数
# RakNetの識別子と応答の版を照合する。
######################################################################################################################################################
def bedrock_status(host, port, version):
    magic = bytes.fromhex('00ffff00fefefefefdfdfdfd12345678')
    request = b'\x01' + struct.pack('>q', int(time.time() * 1000)) + magic + b'\x00' * 8
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as stream:
        stream.settimeout(10)
        stream.connect((host, port))
        stream.send(request)
        data = stream.recv(4096)
    if len(data) < 35 or data[0] != 28 or data[17:33] != magic:
        return False
    size = struct.unpack('>H', data[33:35])[0]
    fields = data[35:35 + size].decode().split(';')
    return len(fields) >= 4 and fields[0] == 'MCPE' and fields[3] == version


######################################################################################################################################################
# nethernet_status 関数
# 公式HTTP discoveryの版を読み、LAN discoveryとは混同しない。
######################################################################################################################################################
def nethernet_status(host, port, version):
    ##################################################################################################################################################
    # NoRedirectクラス
    # 別の宛先への転送を拒否する。
    ##################################################################################################################################################
    class NoRedirect(urllib.request.HTTPRedirectHandler):
        ##############################################################################################################################################
        # redirect_requestメソッド
        # 入力した接続先以外は照会しない。
        ##############################################################################################################################################
        def redirect_request(self, req, fp, code, msg, headers, newurl):
            return None
    with urllib.request.build_opener(NoRedirect()).open('http://' + host + ':' + str(port) + '/v1/join', timeout=10) as response:
        if response.status != 200:
            return False
        raw = response.read(65537)
    if len(raw) > 65536:
        return False
    metadata = json.loads(raw)
    accepted = {version, version.removeprefix('1.')}
    return metadata.get('version') in accepted and type(metadata.get('protocol')) is int and metadata['protocol'] > 0 and metadata.get('transportLayer') == 2


######################################################################################################################################################
# run 関数
# 状態照会の成否だけを返し、認証拒否を推測しない。
######################################################################################################################################################
def run(request):
    checks = {}
    actions = [('M02-04', lambda: java_status(request['host'], 25565, request['protocol']))]
    if request.get('transport') == 'raknet':
        actions.append(('M03-04', lambda: bedrock_status(request['host'], 19132, request['bedrock'])))
    elif request.get('transport') == 'nethernet':
        actions.append(('M03-04', lambda: nethernet_status(request['host'], 19132, request['bedrock'])))
    for number, action in actions:
        try:
            checks[number] = action()
        except Exception:
            checks[number] = False
    try:
        challenge = java_authentication_required(request['host'], 25565, request['protocol'])
    except Exception:
        challenge = False
    return {'status': 'ok', 'checks': checks, 'authentication_challenge': challenge, 'cleanup': True}


if 'payload' in globals():
    print(json.dumps(run(payload)))
