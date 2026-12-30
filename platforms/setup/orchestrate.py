######################################################################################################################################################
# ファイル   : orchestrate.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Repeatable controller bootstrap with private, redacted failure records."""
import base64
import contextlib
import hashlib
import json
import os
from pathlib import Path
import re
import shlex
import sys
import urllib.request

from core.automation_runtime import command; from core.automation_runtime import configure_diagnostics; from core.automation_runtime import github_api; from core.automation_runtime import load_settings; from core.automation_runtime import private_write; from core.automation_runtime import privileged; from core.automation_runtime import require_controller
from core.private_output import check_public_values
from security.ssh_keys import Connection; from security.ssh_keys import SetupError; from security.ssh_keys import load_hosts




HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SETTINGS = ROOT / 'platforms/settings/settings_secret.yml'
ROOK_KEYS = set('ARGS CEPHX_KEY_GENERATION NAMESPACE ROOK_EXTERNAL_FSID ROOK_EXTERNAL_USERNAME ROOK_EXTERNAL_CEPH_MON_DATA ROOK_EXTERNAL_USER_SECRET ROOK_EXTERNAL_DASHBOARD_LINK CSI_RBD_NODE_SECRET CSI_RBD_NODE_SECRET_NAME CSI_RBD_PROVISIONER_SECRET CSI_RBD_PROVISIONER_SECRET_NAME CEPHFS_POOL_NAME CEPHFS_METADATA_POOL_NAME CEPHFS_FS_NAME RESTRICTED_AUTH_PERMISSION RADOS_NAMESPACE SUBVOLUME_GROUP CSI_CEPHFS_NODE_SECRET CSI_CEPHFS_NODE_SECRET_NAME CSI_CEPHFS_PROVISIONER_SECRET CSI_CEPHFS_PROVISIONER_SECRET_NAME RBD_POOL_NAME'.split())


######################################################################################################################################################
# parse_exports 関数
# Rookの出力をシェルとして実行せず解析し、許可したexport項目と必須の接続値だけを取り出す。
# @param  text               : 公式生成スクリプトの出力
# @return 値                  : 接続値の辞書。重複・未知項目・展開を誘う文字・不足は拒否する
######################################################################################################################################################
def parse_exports(text):
    values = {}
    tokens = shlex.split(text)
    if len(tokens) % 2:
        raise SetupError('Rook出力が想定した形式ではありません')
    for index in range(0, len(tokens), 2):
        parts = tokens[index:index + 2]
        if parts[0] != 'export' or '=' not in parts[1]:
            raise SetupError('Rook出力が想定した形式ではありません')
        key, value = parts[1].split('=', 1)
        if key not in ROOK_KEYS or key in values or any(c in value for c in '\r\x00`$') or ('\n' in value and key != 'ARGS'):
            raise SetupError('Rook出力に未確認の項目があります')
        values[key] = value
    for key in ('ROOK_EXTERNAL_FSID', 'ROOK_EXTERNAL_CEPH_MON_DATA', 'ROOK_EXTERNAL_USER_SECRET', 'CSI_CEPHFS_NODE_SECRET', 'CSI_CEPHFS_PROVISIONER_SECRET'):
        if not values.get(key):
            raise SetupError('Rook出力に必要な項目がありません')
    return values


######################################################################################################################################################
# verified_script 関数
# 版を固定したRook公式スクリプトを取得し、lockのSHA-256と照合する。
# @param  name               : 公式ファイル名
# @param  version            : Rook版
# @param  expected           : 期待するchecksum
# @return 値                  : 検証済みスクリプトのバイト列
######################################################################################################################################################
def verified_script(name, version, expected):
    url = f'https://raw.githubusercontent.com/rook/rook/v{version}/deploy/examples/{name}'
    with urllib.request.urlopen(url, timeout=45) as response:
        content = response.read(2 * 1024 * 1024)
    if hashlib.sha256(content).hexdigest() != expected:
        raise SetupError('Rook公式スクリプトがレビュー済みの内容と一致しません')
    return content


######################################################################################################################################################
# deploy_key 関数
# 管理VMの専用Deploy Keyを作成・再利用し、GitHub上の書込み権限と公式host keyを照合する。
# @param  settings           : 対象repositoryとAPI認証
# @param  home               : 専用鍵の保存先
# @return なし
# @note   既存鍵の権限やhost keyが違えば自動交換せず停止する。
######################################################################################################################################################
def deploy_key(settings, home):
    github = settings['github']
    owner, repo = github['owner'], github['repo']
    if not re.fullmatch(r'[A-Za-z0-9-]+', owner) or repo != 'Linux':
        raise SetupError('GitHubの対象を確認してください')
    token = github.get('deploy_key_token') or github.get('token')
    folder = home / '.ssh'
    folder.mkdir(mode=0o700, exist_ok=True)
    from security.deploy_transport import location, owned
    location(settings, home)
    key = folder / 'linux-deploy-ed25519'
    if key.is_symlink():
        raise SetupError('Deploy Keyの保存先がsymlinkです')
    if not key.exists():
        if not token:
            raise SetupError('Deploy Keyの初回登録にはgithub.tokenを記入してください')
        command(['ssh-keygen', '-q', '-t', 'ed25519', '-N', '', '-C', 'linux-deploy', '-f', str(key)])
    owned(key)
    public = command(['ssh-keygen', '-y', '-f', str(key)]).stdout.decode().strip()
    marker = home / '.local/state/linux-setup/deploy-key-ready.json'
    identity = {'repository': owner + '/' + repo, 'public_sha256': hashlib.sha256(public.encode()).hexdigest()}
    matches = []
    writers = []
    readonly = []
    public = ' '.join(public.split()[:2])
    if token:
        for page in range(1, 101):
            keys = github_api(f'/repos/{owner}/{repo}/keys?per_page=100&page={page}', token)
            writers.extend(item for item in keys if item.get('read_only') is False)
            readonly.extend(item for item in keys if item.get('read_only') is not False)
            matches.extend(item for item in keys if ' '.join(item['key'].split()[:2]) == public)
            if len(keys) < 100:
                break
        else:
            raise SetupError('Deploy Keyの一覧が上限を超えました')
    else:
        if marker.is_symlink() or not marker.is_file() or json.loads(marker.read_text()) != identity:
            raise SetupError('登録済みDeploy Keyの所有記録がありません。github.tokenを記入してください')
        matches = [{'read_only': False}]
    if matches and (len(matches) != 1 or matches[0].get('read_only') is not False):
        raise SetupError('既存Deploy Keyの権限が一致しません。自動削除はしません')
    if not matches or github.get('token'):
        from security.github_rules import register
        register(settings, public, writers, github_api, existing=bool(matches), readonly=readonly)
    if github.get('token'):
        from security.github_rules import ensure
        ensure(settings, ' '.join(public.split()[:2]), github_api)
    host_keys = github_api('/meta').get('ssh_keys')
    if not isinstance(host_keys, list) or not host_keys or any(not re.fullmatch(r'(?:ssh-ed25519|ssh-rsa|ecdsa-sha2-nistp256) [A-Za-z0-9+/=]+', value) for value in host_keys):
        raise SetupError('GitHub公式のhost key一覧を確認できません')
    pins = '\n'.join('github.com ' + value for value in host_keys) + '\n'
    known = folder / 'github_known_hosts'
    if known.exists() and known.read_text(encoding='utf-8') != pins:
        raise SetupError('GitHubのhost keyが変更されています。公式の更新情報を確認してください')
    private_write(known, pins)
    # 旧版がリポジトリに保存した送信用設定を外す。
    for option in ('core.sshCommand', 'remote.origin.pushurl'):
        command(['git', 'config', '--local', '--unset-all', option], cwd=ROOT, accepted=(0, 5))
    private_write(marker, json.dumps(identity))


######################################################################################################################################################
# rook_material 関数
# 正常な同一Cephへ公式の制限付き権限を作り、解析済み接続値と検証済みimport処理を非公開で保存する。
# @param  settings           : CephとRook版の設定
# @param  home               : 専用SSH鍵の場所
# @param  state              : 接続状態の保存先
# @param  upgrade            : 更新時だけ既存のCSI利用者の権限を公式scriptで追加する
# @return なし
# @note   lock版・checksum・前回FSIDが違えば停止する。
######################################################################################################################################################
def rook_material(settings, home, state, *, upgrade=False):
    lock = json.loads((ROOT / 'platforms/kubernetes/apps/rook-ceph/rook-scripts.lock.json').read_text(encoding='utf-8'))
    version = settings['versions']['rook_chart']
    if version != lock['version']:
        raise SetupError('Rookの版がレビュー済みlockと一致しません')
    sources = {name: verified_script(name, version, digest) for name, digest in lock['sha256'].items()}
    hosts = load_hosts(settings, ['proxmox', 'control_plane', 'workers'])
    host = next(h for h in hosts if h['name'] == 'pve-01')
    connection = Connection(state, strict=True)
    connection.setup_key = home / '.ssh/id_ed25519'
    connection.known_hosts = home / '.ssh/known_hosts'
    storage = settings['storage']
    for key in ('cephfs_name', 'rbd_pool'):
        if not re.fullmatch(r'[a-z][a-z0-9_-]{0,31}', storage[key]):
            raise SetupError('Cephの対象名が正しくありません')
    args = [
        '--ceph-conf', '/etc/pve/ceph.conf', '--keyring', '/etc/pve/priv/ceph.client.admin.keyring',
        '--namespace', 'rook-ceph-external', '--k8s-cluster-name', 'production',
        '--rbd-data-pool-name', storage['rbd_pool'], '--rados-namespace', 'kubernetes',
        '--cephfs-filesystem-name', storage['cephfs_name'], '--restricted-auth-permission', 'true',
        '--format', 'bash', '--skip-monitoring-endpoint', '--cephx-key-type', 'aes256k'
    ]
    source = sources['create-external-cluster-resources.py']
    script = "set -euo pipefail\n[ \"$(hostname -s)\" = pve-01 ]\numask 077\nwork=$(mktemp -d)\ntrap 'rm -rf -- \"$work\"' EXIT\n"
    destination = HERE / 'rook-ceph-env.sh'
    if destination.exists():
        previous = parse_exports(destination.read_text(encoding='utf-8'))['ROOK_EXTERNAL_FSID']
        script += '[ "$(ceph fsid)" = ' + shlex.quote(previous) + ' ]\n'
    script += "ceph status -f json | python3 -c 'import json,sys; assert json.load(sys.stdin)[\"health\"][\"status\"] == \"HEALTH_OK\"'\n"
    # 公式の生成処理では認証を制限する前にNamespaceを作成する必要がある。
    script += f"rbd namespace list --pool {shlex.quote(storage['rbd_pool'])} --format json > \"$work/namespaces.json\"\n"
    script += "if ! python3 -c 'import json,sys; sys.exit(0 if \"kubernetes\" in json.load(open(sys.argv[1])) else 1)' \"$work/namespaces.json\"; then\n"
    script += f"  rbd namespace create {shlex.quote(storage['rbd_pool'])}/kubernetes\nfi\n"
    script += "base64 -d > \"$work/create.py\" <<'SOURCE'\n" + base64.b64encode(source).decode() + '\nSOURCE\n'
    if upgrade:
        if destination.is_symlink() or not destination.is_file():
            raise SetupError('外部Cephの更新前の接続記録がありません')
        old = parse_exports(destination.read_text(encoding='utf-8'))
        generation = old.get('CEPHX_KEY_GENERATION', '0')
        if not re.fullmatch(r'\d+', generation):
            raise SetupError('外部Cephの利用者の世代が不正です')
        for key in ('CSI_RBD_NODE_SECRET_NAME', 'CSI_RBD_PROVISIONER_SECRET_NAME', 'CSI_CEPHFS_NODE_SECRET_NAME', 'CSI_CEPHFS_PROVISIONER_SECRET_NAME'):
            name = old.get(key, '')
            if not re.fullmatch(r'csi-(?:rbd|cephfs)-(?:node|provisioner)-[a-z0-9_-]+', name):
                raise SetupError('更新するCSI利用者の所有を確認できません')
            user = 'client.' + name + ('.' + generation if int(generation) else '')
            script += 'ceph auth get ' + shlex.quote(user) + ' >/dev/null\n'
            script += 'python3 "$work/create.py" ' + shlex.join(args + ['--upgrade', '--run-as-user', user]) + ' >/dev/null\n'
    script += 'python3 "$work/create.py" ' + shlex.join(args) + '\n'
    result = connection.with_sudo(host, script)
    if result.returncode:
        raise SetupError('pve-01でRook接続資材を作成できませんでした')
    values = parse_exports(result.stdout)
    if destination.exists():
        old = parse_exports(destination.read_text(encoding='utf-8'))
        if old['ROOK_EXTERNAL_FSID'] != values['ROOK_EXTERNAL_FSID']:
            raise SetupError('CephのFSIDが以前の接続先と一致しません')
    private_write(destination, ''.join(f'export {key}={shlex.quote(value)}\n' for key, value in values.items()))
    reviewed = HERE / 'rook-reviewed' / version
    private_write(reviewed / 'import-external-cluster.sh', sources['import-external-cluster.sh'])
    private_write(reviewed / 'import-external-cluster.sha256', lock['sha256']['import-external-cluster.sh'] + '\n')


######################################################################################################################################################
# require_current 関数
# 生成や公開の前にmainの進みを検出する。未送信の構築commitは再送できる。
######################################################################################################################################################
def require_current(*, retry=False):
    command(['git', '-c', 'credential.helper=', 'fetch', 'origin', 'main'], cwd=ROOT)
    head = command(['git', 'rev-parse', 'HEAD'], cwd=ROOT).stdout.strip()
    upstream = command(['git', 'rev-parse', 'FETCH_HEAD'], cwd=ROOT).stdout.strip()
    if head != upstream:
        if retry and command(['git', 'merge-base', '--is-ancestor', 'FETCH_HEAD', 'HEAD'], cwd=ROOT, accepted=(0, 1)).returncode == 0:
            return
        raise SetupError('mainと手元の版が違います。sync-repositoryで合わせてください')


######################################################################################################################################################
# generation_record 関数
# 共通ロックを持つ操作だけが、作業ツリー外の生成記録を更新する。
######################################################################################################################################################
def generation_record():
    return Path.home() / '.local/state/linux-setup/generated.json'


######################################################################################################################################################
# generation_path 関数
# 生成先は作業ツリー内の実ファイルに限る。
######################################################################################################################################################
def generation_path(path):
    relative = path.relative_to(ROOT).as_posix()
    if not relative.startswith('platforms/kubernetes/') or path.resolve() != path or '..' in path.parts:
        raise SetupError('生成先が対象外です')
    return relative


######################################################################################################################################################
# generated_status 関数
# 登録一覧と作業ツリーの両方を確認する。
######################################################################################################################################################
def generated_status():
    status = command(['git', 'status', '--porcelain', '-z', '--untracked-files=all'], cwd=ROOT).stdout.decode()
    return [entry for entry in status.split('\0') if entry]


######################################################################################################################################################
# checked_generation 関数
# 作成元の版、内容、実行権限が一致する変更だけを認める。
######################################################################################################################################################
def checked_generation(entries):
    marker = generation_record()
    head = command(['git', 'rev-parse', 'HEAD'], cwd=ROOT).stdout.decode().strip()
    record = {'root': str(ROOT), 'head': head, 'files': {}}
    if marker.exists():
        saved = json.loads(marker.read_text(encoding='utf-8'))
        if saved['root'] != record['root'] or saved['head'] != head:
            raise SetupError('生成時と作業場所または版が異なります')
        record = saved
    for entry in entries:
        relative = entry[3:]
        path = ROOT / relative
        expected = record['files'].get(relative)
        if not expected or entry[:2] not in (' M', '??', 'M ', 'A ') or generation_path(path) != relative:
            raise SetupError('生成時の記録にない変更があります')
        if not path.is_file() or hashlib.sha256(path.read_bytes()).hexdigest() != expected or path.stat().st_mode & 0o111:
            raise SetupError('生成後にファイルが変更されています')
        if entry[0] in 'MA':
            index = command(['git', 'ls-files', '--stage', '--', relative], cwd=ROOT).stdout
            if not index.startswith(b'100644 '):
                raise SetupError('生成後に登録時の権限が変更されています')
            staged = command(['git', 'show', ':' + relative], cwd=ROOT).stdout
            if hashlib.sha256(staged).hexdigest() != expected:
                raise SetupError('生成後に登録一覧が変更されています')
    return record


######################################################################################################################################################
# write_generated 関数
# 書き換えの前に生成内容のハッシュを保存し、ファイル単位で入れ替える。
######################################################################################################################################################
def write_generated(outputs):
    record = checked_generation(generated_status())
    changes = {}
    for path, data in outputs.items():
        relative = generation_path(path)
        if path.exists() and path.read_bytes() == data:
            continue
        # 封印済みの値は記録にも退避にも含めない。無効化した機能の空の定義だけを許す。
        if relative.startswith('platforms/kubernetes/apps/secrets/') and data != b'# Disabled by features in settings.\n':
            raise SetupError('封印済みの資格情報を自動で変更できません')
        changes[path] = data
        record['files'][relative] = hashlib.sha256(data).hexdigest()
    if not changes:
        return
    marker = generation_record()
    private_write(marker, json.dumps(record))
    if os.name == 'posix':
        directory = os.open(marker.parent, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    candidate = marker.with_name('generated-next')
    for path, data in changes.items():
        private_write(candidate, data)
        candidate.chmod(0o644)
        os.replace(candidate, path)


######################################################################################################################################################
# recover_generated 関数
# 中断時の生成物だけが残った場合に限り、まとめて退避する。
######################################################################################################################################################
def recover_generated():
    marker = generation_record()
    if not marker.exists():
        return
    entries = generated_status()
    if entries:
        checked_generation(entries)
        paths = [entry[3:] for entry in entries]
        command(['git', '--literal-pathspecs', '-c', 'user.name=Linux Setup', '-c', 'user.email=setup@localhost', 'stash', 'push', '--include-untracked', '-m', 'interrupted setup render', '--', *paths], cwd=ROOT)
        if generated_status():
            raise SetupError('生成物の退避後に変更が残っています')
    marker.unlink()


######################################################################################################################################################
# generated_changes 関数
# 強制終了後の再実行と例外終了で同じ照合を行う。
######################################################################################################################################################
@contextlib.contextmanager
def generated_changes():
    recover_generated()
    if generated_status():
        raise SetupError('未登録の変更があります。生成を始める前に確認してください')
    try:
        yield
    except (Exception, KeyboardInterrupt):
        recover_generated()
        raise
    if generation_record().exists() and not generated_status():
        generation_record().unlink()


######################################################################################################################################################
# destinations 関数
# 環境設定と公開状態の生成先を列挙する。
######################################################################################################################################################
def destinations():
    from bootstrap.render_environment import FILES
    from network.public_network import NAMESPACES
    prefix = 'platforms/kubernetes/apps/'
    names = set(FILES) | set(json.loads((ROOT / 'platforms/setup/maintenance/optional-baseline.json').read_bytes()))
    names.update(prefix + name + '/' + name + '-netpol.yml' for name in (*NAMESPACES, 'monitoring'))
    names.update(prefix + 'homepage/homepage-' + part + '.yml' for part in ('assets', 'fonts', 'configuration', 'information'))
    names.update(prefix + 'cloudflare/' + part for part in ('cloudflare-deployment.yml', 'cloudflare-status.yml', 'public-egress.yml', 'monitor/publication-monitor.json'))
    names.update(prefix + 'secrets/' + part + '-secret.yml' for part in ('alertmanager-discord', 'cloudflare', 'navidrome-smb'))
    return names


######################################################################################################################################################
# verify_output 関数
# 生成元と親、全差分のパス、モード、内容を送信するcommitそのもので照合する。
######################################################################################################################################################
def verify_output(settings, revision, parents, approved):
    from security.deploy_transport import environment
    if not parents or not all(re.fullmatch('[a-f0-9]{40}', item) for item in [revision, *parents]):
        raise SetupError('送信対象の版が不正です')
    options = dict(cwd=ROOT, env=environment())
    actual = command(['git', 'rev-list', '--parents', '-n1', revision], **options).stdout.decode().split()
    diff = command(['git', 'diff', '--no-renames', '--name-only', '-z', parents[0], revision], **options).stdout.decode().split('\0')
    if actual != [revision, *parents] or (not approved and len(parents) == 1) or set(diff[:-1]) != set(approved) or diff[-1]:
        raise SetupError('送信対象が生成した差分と違います')
    if not set(approved) <= destinations():
        raise SetupError('生成先一覧にない変更があります')
    for name, digest in approved.items():
        if not re.fullmatch(r'platforms/kubernetes/(?:[\w.-]+/)*[\w.-]+\.yml|platforms/kubernetes/apps/cloudflare/monitor/publication-monitor\.json', name) or '..' in name:
            raise SetupError('生成対象のパスが違います')
        entry = command(['git', 'ls-tree', revision, '--', name], **options).stdout
        data = command(['git', 'show', revision + ':' + name], **options).stdout
        if name.startswith('platforms/kubernetes/apps/secrets/') and data != b'# Disabled by features in settings.\n':
            raise SetupError('無効化の印以外を送信できません')
        if not entry.startswith(b'100644 blob ') or hashlib.sha256(data).hexdigest() != digest:
            raise SetupError('生成物の内容または権限が違います')
        check_public_values(data, settings)


######################################################################################################################################################
# push_settings 関数
# 公開停止を含む設定反映は固定した版からmainだけを更新する。
######################################################################################################################################################
def push_settings(settings, home, revision, plans):
    from security.deploy_transport import transport, environment, destination
    destination(ROOT, command)
    ssh, url = transport(settings, home, command)
    if revision not in plans or set(plans) != {revision, *plans[revision][0][1:]}:
        raise SetupError('生成記録が不足しています')
    for commit, (parents, files) in plans.items():
        verify_output(settings, commit, parents, files)
    from security.review_queue import generated

    ##################################################################################################################################################
    # query 関数
    # 送信後の点検と同じ親、履歴、生成内容を照合する。
    ##################################################################################################################################################
    def query(*args):
        return command(['git', *args], cwd=ROOT, env=environment()).stdout

    repo = {'owner': {'login': settings['github']['owner']}}
    if not generated(plans[revision][0][0], revision, repo, query):
        raise SetupError('送信する履歴が再生成した内容と違います')
    command(['git', '-c', 'core.hooksPath=/dev/null', '-c', 'core.sshCommand=' + ssh, 'push', '--no-follow-tags', '--recurse-submodules=no', url, revision + ':refs/heads/main'], cwd=ROOT, env=environment())


######################################################################################################################################################
# publish_generated 関数
# 生成対象manifestと未送信履歴の公開検査を行い、差がある場合だけDeploy Keyで登録・送信する。
# @param  settings           : GitHubと秘密検査の設定
# @param  home               : 専用鍵の保存先
# @return なし
# @note   対象外の変更・symlink・秘密の混入・履歴の分岐は拒否する。
######################################################################################################################################################
def publish_generated(settings, home):
    status = generated_status()
    paths = []
    for entry in status:
        path = entry[3:]
        if entry[:2] not in (' M', '??') or not path.startswith('platforms/kubernetes/'):
            raise SetupError('自動生成対象以外の未登録変更があります。登録済みの資材から実行してください')
        paths.append(path)
    if paths:
        checked_generation(status)
    command(['python3', str(HERE / 'validate/validate_publication.py')], cwd=ROOT)
    # リポジトリを作り直した後も、公開HTTPSの読取りにはPATを必要としない。
    command(['git', '-c', 'credential.helper=', 'fetch', 'origin', 'main'], cwd=ROOT)
    command(['git', 'merge-base', '--is-ancestor', 'origin/main', 'HEAD'], cwd=ROOT)
    head = command(['git', 'rev-parse', 'HEAD'], cwd=ROOT).stdout.strip()
    upstream = command(['git', 'rev-parse', 'origin/main'], cwd=ROOT).stdout.strip()
    if not paths and head == upstream:
        print('公開資材に差分がないため、Deploy Key登録とpushを省きます', flush=True)
        return
    receipt = generation_record().with_name('push-generated.json')
    if paths and head != upstream:
        raise SetupError('先に前回の生成物を送信してください')
    if paths:
        record = checked_generation(status)
        approved = {path: record['files'][path] for path in paths}
        private_write(receipt, json.dumps(dict(parent=head.decode(), files=approved)))
    else:
        if receipt.is_symlink() or not receipt.is_file():
            raise SetupError('再送する生成物の記録がありません')
        saved = json.loads(receipt.read_text())
        if saved['parent'] != upstream.decode():
            raise SetupError('生成元が一致しません')
        approved = saved['files']
    deploy_key(settings, home)
    if paths:
        if generated_status() != status:
            raise SetupError('登録前に作業ツリーが変更されました')
        checked_generation(status)
        command(['git', 'add', '--', *paths], cwd=ROOT)
        email = settings['github']['owner'] + '@users.noreply.github.com'
        identity = dict(
            os.environ, GIT_AUTHOR_NAME='Linux Setup', GIT_COMMITTER_NAME='Linux Setup',
            GIT_AUTHOR_EMAIL=email, GIT_COMMITTER_EMAIL=email
        )
        command(['git', 'commit', '-m', 'chore(settings): render approved environment'], cwd=ROOT, env=identity)
    # 通信障害の前にコミットが済んでいる場合もあるため、送信も再試行する。
    revision = command(['git', 'rev-parse', 'HEAD'], cwd=ROOT).stdout.decode().strip()
    push_settings(settings, home, revision, {revision: ([upstream.decode()], approved)})
    receipt.unlink(missing_ok=True)


######################################################################################################################################################
# check_publication_target 関数
# 現在のbranch・upstream・取得URLが、指定したLinuxのmainにそろっているか確認する。
# @param  settings           : GitHub所有者とGit revision
# @return なし
# @note   別の公開先やbranchはSetupError。
######################################################################################################################################################
def check_publication_target(settings):
    expected = f"https://github.com/{settings['github']['owner']}/Linux.git"
    if settings['versions'].get('git_revision', 'main') != 'main':
        raise SetupError('初回構築の公開先はmainに固定されています')
    for args, value in (
        (['branch', '--show-current'], 'main'),
        (['rev-parse', '--abbrev-ref', '--symbolic-full-name', '@{u}'], 'origin/main'),
        (['remote', 'get-url', 'origin'], expected)
    ):
        if command(['git', *args], cwd=ROOT).stdout.decode().strip() != value:
            raise SetupError('取得元、作業branch、upstreamが初回構築の対象と一致しません')


######################################################################################################################################################
# install_resume 関数
# 再起動要求印がある時だけ同じ構築を再開するsystemd serviceを有効化する。
# @param  settings           : sudo用設定
# @param  home               : 実行ユーザーのホーム
# @param  state              : 再開印の保存先
# @param  publish            : 公開資材の登録option
# @return なし
# @note   HOMEとPATHを明示し、対話のない起動でも同じ資材を使う。
######################################################################################################################################################
def install_resume(settings, home, state, publish='--no-publish'):
    import getpass
    user = getpass.getuser()
    if any(c in str(HERE) for c in '\n\r"%'):
        raise SetupError('再開用パスに使用できない文字があります')
    unit = f'''[Unit]
Description=Resume approved Linux initial setup
Wants=network-online.target
After=network-online.target
ConditionPathExists={state}/reboot-requested
[Service]
Type=oneshot
User={user}
Environment="HOME={home}"
Environment="PATH={home}/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
WorkingDirectory={HERE}
ExecStart=/bin/bash "{HERE}/setup.sh" all --yes {publish}
TimeoutStartSec=infinity
UMask=0077
StandardOutput=journal
StandardError=journal
[Install]
WantedBy=multi-user.target
'''
    privileged(settings, ['install', '-m', '0644', '/dev/stdin', '/etc/systemd/system/linux-setup-resume.service'], data=unit.encode())
    privileged(settings, ['systemctl', 'daemon-reload'])
    privileged(settings, ['systemctl', 'enable', 'linux-setup-resume.service'])


######################################################################################################################################################
# run 関数
# 再開serviceを準備し、道具・Rook・生成資材・事前検査・予行・構築を順番に実行する。
# @param  settings           : 構築設定
# @param  home               : 管理ユーザーのホーム
# @param  state              : 状態先
# @param  publish            : 資材登録の指定
# @return 値                  : 完了0、再起動予約75。段階の失敗で後続へ進まない
######################################################################################################################################################
def run(settings, home, state, publish='--no-publish'):
    if publish not in ('--publish', '--no-publish'):
        raise SetupError('公開の指定が正しくありません')
    env = dict(os.environ, LINUX_SETUP_ORCHESTRATED='1', PATH=str(home / '.local/bin') + ':' + os.environ['PATH'])
    marker = state / 'reboot-requested'
    options = state / 'resume-options.json'
    record = json.loads(options.read_bytes()) if options.exists() else {}
    record['publish'] = publish
    marker.unlink(missing_ok=True)
    private_write(options, json.dumps(record))
    install_resume(settings, home, state, publish)
    steps = [
        ('bootstrap', lambda: command(['bash', str(HERE / 'bootstrap/bootstrap.sh'), '--yes'], env=env)),
        ('rook-material', lambda: rook_material(settings, home, state)),
        ('publish-settings', lambda: publish_generated(settings, home)),
        ('precheck', lambda: command(['bash', str(HERE / 'setup.sh'), 'all', '--precheck'], env=env)),
        ('dry-run', lambda: command(['bash', str(HERE / 'setup.sh'), 'all', '--dry-run', '--yes', '--no-publish'], env=env)),
        ('all', lambda: command(['bash', str(HERE / 'setup.sh'), 'all', '--yes', publish], env=env, timeout=14400)),
    ]
    for name, step in steps:
        print(f'{name}: 開始', flush=True)
        try:
            step()
        except SetupError:
            if name == 'all' and marker.exists():
                if (state / 'operations-ready').is_file():
                    from core.operations_runtime import Remote
                    from maintenance.control_watch_setup import planned
                    planned(Remote(settings), record, lambda: private_write(options, json.dumps(record)))
                privileged(settings, ['systemd-run', '--unit=linux-setup-reboot', '--on-active=15', '/usr/sbin/reboot'])
                print('ubuntu-101を再起動し、同じ手順を自動で再開します', flush=True)
                return 75
            print(f'{name}: 失敗。後続処理は行いません', flush=True)
            raise
        print(f'{name}: 完了', flush=True)
    if 'watch' in record:
        from core.operations_runtime import Remote
        from maintenance.control_watch_setup import planned
        planned(Remote(settings), record, None, finish=True)
        private_write(options, json.dumps({'publish': publish}))
    privileged(settings, ['systemctl', 'disable', 'linux-setup-resume.service'])
    return 0


######################################################################################################################################################
# confirm_initial 関数
# 操作するサーバーとGitHubへの登録範囲を示し、--yesがなければ対話確認を要求する。
# @param  yes                : 事前の実行承認があるか
# @return なし
# @note   確認のない実行はSetupError。
######################################################################################################################################################
def confirm_initial(yes):
    print('対象: ubuntu-101・201・301のKubernetesと、pve-01のRook接続権限。', flush=True)
    print('GitHub: 設定で指定したLinuxのmainへ、変更があれば環境用manifestとDeploy Keyを登録します。', flush=True)
    if not yes and (not sys.stdin.isatty() or input('初回構築を開始する場合は yes と入力してください: ') != 'yes'):
        raise SetupError('本実行の確認がないため停止しました')


######################################################################################################################################################
# main 関数
# 管理VMとGit取得先を確認し、共通ロックを取って承認された初回構築を始める。
# @return 値                  : 構築の終了コード。秘密を含む詳細は例外表示へ出さない
######################################################################################################################################################
def main():
    import fcntl
    settings = load_settings(SETTINGS)
    require_controller(settings)
    check_publication_target(settings)
    home = Path.home()
    state = home / '.local/state/linux-setup'
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    configure_diagnostics(settings, state / 'logs')
    with (state / 'running.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        confirm_initial('--yes' in sys.argv)
        recover_generated()
        require_current(retry=True)
        with generated_changes():
            return run(settings, home, state, '--publish' if '--publish' in sys.argv or '--release' in sys.argv else '--no-publish')


if __name__ == '__main__':
    try:
        raise SystemExit(main())
    except SetupError as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1)
    except (OSError, ValueError, KeyError):
        print('自動構築を停止しました。設定と直前の手順名を確認してください。秘密の詳細は表示しません', file=sys.stderr)
        raise SystemExit(1)
