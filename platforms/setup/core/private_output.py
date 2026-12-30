######################################################################################################################################################
# ファイル   : private_output.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Redact diagnostics and reject publication of private setting values."""
import base64
import json
import re
import urllib.parse

from security.ssh_keys import SetupError




# 公開するKubernetes資源には指定したパスだけを許可する。
# 未知の項目は非公開とし、認証情報を示す名前は除外しない。
PUBLIC_PATHS = (
    r'github\.(owner|repo)',
    r'versions\.(ansible|ansible_core|containerd|pre_commit|argocd_cli|kubeconform|actionlint|yq|kubeseal|helm|calico|rook_chart|sealed_secrets_chart|smb_csi_chart|monitoring_chart|metallb_chart|argocd_chart|git_revision|resolved_at)',
    r'kubernetes\.(version|version_minor|package_version|pod_network_cidr|service_network_cidr)',
    r'network\.(lan_cidr|gateway|metallb_pool|mariadb_cluster_ip)',
    r'network\.dns_servers\.\d+', r'network\.service_ips\.(argocd|alertmanager|grafana|prometheus|phpmyadmin|homepage|minecraft_proxy|minecraft_server1|minecraft_server2|navidrome)',
    r'nodes\.(proxmox|control_plane|workers)\.\d+\.(name|ip)',
    r'safety\.protected_hosts\.\d+\.(name|ip)',
    r'backup\.(smb_server|smb_share|smb_username)',
    r'storage\.(cephfs_name|cephfs_data_pool|rbd_pool)',
    r'username', r'nodes\.(proxmox|control_plane|workers)\.\d+\.username',
    r'databases\.(oss|address)', r'databases\.database[1-3]\.(username|databasename)',
    r'smb\.(share|username|ip)', r'kubernetes\.cri_socket',
    r'firewall\.pve-0[456]\.(allow|close)\.\d+\.protocol',
    r'applications\.(navidrome)\.admin_user',
    r'applications\.minecraft\.(operators|whitelist)\.\d+',
    r'proxmox\.(cluster_name|image\.(url|file|sha256))',
    r'proxmox\.vms\.\d+\.(name|node|disk)',
    r'github\.(api_version|build_release_workflow|build_release_ref)',
)

CREDENTIAL_PATH = re.compile(r'password|token|secret|key|webhook|url|domain|email|hostname', re.I)
# 設定に使う語句だけを扱い、認証項目を検査対象から外さない。
COMMON_VALUES = {
    'true', 'false', 'yes', 'no', 'auto', 'none', 'null', 'default', 'main',
    'mysql', 'mariadb', 'postgresql', 'tcp', 'udp', 'Asia/Tokyo', 'UTC'
}


######################################################################################################################################################
# private_entries 関数
# 設定をたどり、伏せ字または公開拒否の対象となる値と項目名を列挙する。
# @param  settings           : 秘密を含む設定辞書
# @param  publication        : Trueなら公開許可パス以外も拒否対象にする
# @return iterator           : 項目パス、文字列値、資格情報扱いの真偽値
######################################################################################################################################################
def private_entries(settings, *, publication=False):
    ##################################################################################################################################################
    # walk 関数
    # 辞書とリストの位置を保ちながら文字列を調べ、許可済みの項目だけを除く。
    # @param  value              : 現在の設定値
    # @param  path               : ドット区切りの項目パス
    # @return iterator           : 非公開の項目と値。空値と非文字列は返さない
    ##################################################################################################################################################
    def walk(value, path=''):
        if isinstance(value, dict):
            for key, item in value.items():
                yield from walk(item, f'{path}.{key}' if path else key)
        elif isinstance(value, list):
            for index, item in enumerate(value):
                yield from walk(item, f'{path}.{index}')
        elif isinstance(value, str) and value:
            if re.fullmatch(r'cloudflare\.(hostnames|origins)\..*|cloudflare\.access_session', path):
                return
            sensitive = bool(CREDENTIAL_PATH.search(path))
            if publication and any(re.fullmatch(pattern, path) for pattern in PUBLIC_PATHS):
                return
            if publication and not sensitive and value in COMMON_VALUES:
                return
            if publication or sensitive:
                yield path, value, sensitive
    yield from walk(settings)


######################################################################################################################################################
# private_values 関数
# 診断処理などで同じ値を重複して扱わないよう非公開文字列を集合にする。
# @param  settings           : 設定辞書
# @param  publication        : 公開資材用の判定規則を使うか
# @return set                : 非公開の文字列値
######################################################################################################################################################
def private_values(settings, *, publication=False):
    return {value for _, value, _ in private_entries(settings, publication=publication)}


######################################################################################################################################################
# variants 関数
# 生の値だけでなく、出力やmanifestに現れ得る符号化表現を列挙する。
# @param  values             : 非公開文字列の集合またはリスト
# @return iterator : 生文字列、JSONエスケープ、URLエンコード、Base64表現
######################################################################################################################################################
def variants(values):
    for value in values:
        yield value
        yield json.dumps(value, ensure_ascii=True)[1:-1]
        yield urllib.parse.quote(value, safe='')
        yield base64.b64encode(value.encode()).decode()


######################################################################################################################################################
# redact 関数
# 診断出力から設定の秘密、鍵、アドレス、不透明な長い文字列を伏せる。
# @param  text               : 文字列またはbytesの診断出力
# @param  settings           : 伏せる値の照合に使う設定
# @return str                : 制御色を取り除き、秘密に相当する箇所を置き換えた出力
# @note   長い秘密から先に置き換え、短い一致で長い値の一部を残さない。
######################################################################################################################################################
def redact(text, settings):
    if isinstance(text, bytes):
        text = text.decode('utf-8', errors='replace')
    text = re.sub(r'\x1b\[[0-9;]*[A-Za-z]', '', text)
    for value in sorted(set(variants(private_values(settings))), key=len, reverse=True):
        text = text.replace(value, '[PRIVATE]')
    text = re.sub(r'-----BEGIN [^-]+-----[\s\S]*?-----END [^-]+-----', '[KEY]', text)
    text = re.sub(r'(?:ssh-(?:rsa|ed25519)|ecdsa-\S+)\s+\S+', '[PUBLIC KEY]', text)
    text = re.sub(r'(?i)\b(?:https?://\S+|[\w.+-]+@[\w.-]+|(?:[a-z0-9-]+\.)+[a-z]{2,}(?::\d+)?(?:/\S*)?)', '[ADDRESS]', text)
    return re.sub(r'\b[A-Za-z0-9+/_-]{32,}={0,2}\b', '[OPAQUE]', text)


######################################################################################################################################################
# check_public_values 関数
# 登録予定のbytesを設定値と照合し、秘密を含んだ公開を拒否する。
# @param  content            : 検査対象ファイルのbytes
# @param  settings           : 公開許可パスと秘密値を判断する設定
# @return なし
# @note   拒否対象が見つからなかった場合だけ戻る。
# @error 検出時は値を表示せず、項目名を示してSetupErrorで停止する。
######################################################################################################################################################
def check_public_values(content, settings):
    if content.startswith(b'PK\x03\x04'):
        raise SetupError('登録予定の圧縮ファイルを秘密検査できません')
    # 符号化した値やバイナリも除外せず、バイト列で検査する。
    found = set()
    for path, value, sensitive in private_entries(settings, publication=True):
        for variant in set(variants([value])):
            raw = variant.encode()
            if sensitive or len(value) >= 8:
                matched = raw in content
            else:
                # 未知の短い語は単独で現れた場合に非公開とする。
                # 別の識別子の一部に含まれるだけなら一致とみなさない。
                matched = re.search(rb'(?<![A-Za-z0-9_])' + re.escape(raw) + rb'(?![A-Za-z0-9_])', content)
            if matched:
                found.add(path)
                break
    if found:
        raise SetupError('登録予定のファイルに非公開の設定値が含まれています。項目: ' + ', '.join(sorted(found)))
