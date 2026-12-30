######################################################################################################################################################
# ファイル   : sync_repository.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Align the nine approved hosts with a recreated public repository, retaining old trees."""
from pathlib import Path
import sys
import re
import json
import time
import os
import socket

# 直接実行でもsetupの共通部品を読み込めるよう、基点をそろえる。
sys.path.insert(0, str(next(parent for parent in Path(__file__).resolve().parents if (parent / 'setup.sh').is_file() and (parent / 'site.yml').is_file())))

from core.automation_runtime import command; from core.automation_runtime import configure_diagnostics; from core.automation_runtime import load_settings; from core.automation_runtime import require_controller
from security.ssh_keys import Connection; from security.ssh_keys import SetupError; from security.ssh_keys import load_hosts; from security.ssh_keys import with_values






HERE = Path(__file__).resolve().parents[1]
ROOT = HERE.parents[1]
SYNC = r'''set -euo pipefail
private_files=(platforms/settings/settings_secret.yml platforms/setup/rook-ceph-env.sh platforms/settings/update-runtime.secret)
history_saved() {
    local refs ref oid
    refs=$(git -C "$backup/Linux" for-each-ref --format='%(refname) %(objectname)') || return 1
    git -C "$tree" merge-base --is-ancestor "$previous" "$pending_commit" 2>/dev/null || return 1
    while read -r ref oid; do
        [ "$ref" != refs/stash ] || return 1
        git -C "$tree" merge-base --is-ancestor "$oid" "$pending_commit" 2>/dev/null || return 1
    done <<< "$refs"
}
finish_private_move() {
    [ -s "$journal" ] || return 0
    IFS= read -r backup < "$journal"
    case "$backup" in "$HOME"/Linux-before-sync-????????) ;; *) return 22;; esac
    candidate=$(sed -n '2p' "$journal")
    pending_commit=$(sed -n '3p' "$journal")
    case "$candidate" in "$HOME"/Linux-new-????????) ;; *) return 22;; esac
    [[ "$pending_commit" =~ ^[a-f0-9]{40}$ ]]
    if [ ! -d "$backup/Linux" ]; then
        [ -d "$tree/.git" ] && [ ! -L "$tree" ] && [ -d "$candidate/.git" ] && [ ! -L "$candidate" ]
        [ "$(git -C "$candidate" rev-parse HEAD)" = "$pending_commit" ]
        mv -- "$tree" "$backup/Linux"
    fi
    [ -d "$backup/Linux" ] && [ ! -L "$backup" ] && [ ! -L "$backup/Linux" ]
    if [ ! -e "$tree" ]; then
        [ -d "$candidate/.git" ] && [ ! -L "$candidate" ]
        [ "$(git -C "$candidate" rev-parse HEAD)" = "$pending_commit" ]
        mv -- "$candidate" "$tree"
    fi
    [ -d "$tree/.git" ] && [ ! -L "$tree" ]
    [ "$(git -C "$tree" rev-parse HEAD)" = "$pending_commit" ]
    for relative in "${private_files[@]}"; do
        old="$backup/Linux/$relative"
        new="$tree/$relative"
        [ -e "$old" ] || continue
        [ -f "$old" ] && [ ! -L "$old" ] && [ -f "$new" ] && [ ! -L "$new" ]
        [ "$(realpath -- "$old")" = "$old" ] && [ "$(realpath -- "$new")" = "$new" ]
        cmp -s -- "$old" "$new"
        mv -- "$old" "$new"
        chmod 600 "$new"
    done
    previous=$(git -C "$backup/Linux" rev-parse HEAD)
    extra=$(git -C "$backup/Linux" status --porcelain --ignored --untracked-files=all)
    if [ -z "$extra" ] && history_saved; then
        digest=$(tar --sort=name -cf - -C "$backup" Linux | sha256sum)
        printf 'linux-sync %s %s %s\n' "${backup##*/}" "$previous" "${digest%% *}"
    fi
    : > "$journal"
}
main() {
    [ "$(hostname -s)" = "$NODE" ]
    umask 077
    tree="$HOME/Linux"
    journal="$HOME/.local/state/linux-setup/repository-sync-private"
    mkdir -p -- "$(dirname "$journal")"
    [ ! -L "$journal" ]
    finish_private_move
    [ -d "$tree/.git" ] && [ ! -L "$tree" ]
    [ -z "$(git -C "$tree" status --porcelain --untracked-files=normal)" ]
    [ "$(git -C "$tree" remote get-url origin)" = "$URL" ]
    if [ "$(git -C "$tree" rev-parse HEAD)" = "$COMMIT" ]; then exit 0; fi
    candidate=$(mktemp -d "$HOME/Linux-new-XXXXXXXX")
    git -c credential.helper= clone -q --branch main --single-branch -- "$URL" "$candidate"
    [ "$(git -C "$candidate" rev-parse HEAD)" = "$COMMIT" ]
    for relative in "${private_files[@]}"; do
        if [ -e "$tree/$relative" ]; then
            [ -f "$tree/$relative" ] && [ ! -L "$tree/$relative" ]
            [ "$(realpath -- "$tree/$relative")" = "$tree/$relative" ]
            [ "$(realpath -m -- "$candidate/$relative")" = "$candidate/$relative" ]
            install -m 600 "$tree/$relative" "$candidate/$relative"
        fi
    done
    backup=$(mktemp -d "$HOME/Linux-before-sync-XXXXXXXX")
    # Record every rename before it happens; an interrupted migration resumes.
    journal_temp=$(mktemp "${journal}.XXXXXXXX")
    printf '%s\n' "$backup" "$candidate" "$COMMIT" > "$journal_temp"
    mv -- "$journal_temp" "$journal"
    finish_private_move
}
main </dev/null
'''


######################################################################################################################################################
# remember_copy 関数
# 私有ファイルを移し終えた旧資材の所有と照合値を記録する。
######################################################################################################################################################
def remember_copy(state, node, output):
    from core.automation_runtime import private_write
    marker = state / 'cluster-uid'
    if not marker.is_file():
        return
    uid = marker.read_text().strip()
    for line in output.splitlines():
        match = re.fullmatch(r'linux-sync (Linux-before-sync-[A-Za-z0-9]{8}) ([a-f0-9]{40}) ([a-f0-9]{64})', line)
        if match:
            name, commit, digest = match.groups()
            path = state / 'sync-copies' / node / (name + '.json')
            path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            private_write(path, json.dumps(dict(cluster_uid=uid, node=node, name=name, commit=commit, digest=digest, created=time.time(), history_checked=True)))


######################################################################################################################################################
# prune_copies 関数
# 保管数を超えた旧資材だけを承認後に同じユーザーで再照合して整理する。
######################################################################################################################################################
def prune_copies(settings, state, protected, verified_at):
    from backup.backup_cleanup import confirm
    from core.operations_runtime import Remote
    parent = state / 'sync-copies'
    if not parent.is_dir() or parent.is_symlink():
        return
    uid = (state / 'cluster-uid').read_text().strip()
    remote = Remote(settings)
    candidates = []
    for node in remote.hosts:
        folder = parent / node
        if folder.is_symlink():
            raise SetupError('同期記録の保存先がリンクです')
        copies = []
        for path in folder.glob('Linux-before-sync-*.json'):
            if path.is_symlink() or not re.fullmatch(r'Linux-before-sync-[A-Za-z0-9]{8}', path.stem):
                raise SetupError('同期の記録名が不正です')
            row = json.loads(path.read_text())
            if row['name'] != path.stem or row['cluster_uid'] != uid or row['node'] != node or not re.fullmatch('[0-9a-f]{64}', row['digest']):
                raise SetupError('同期した旧資材の対象が違います')
            if row.get('history_checked') is True:
                copies.append((row['created'], path, row))
        for created, path, row in sorted(copies, reverse=True)[settings['backup']['keep_weekly']:]:
            if row['commit'] not in protected and created < verified_at:
                candidates.append((path, row))
    if not candidates:
        return
    confirm('同期済みの旧資材を削除します。' + '、'.join(row['node'] + '/' + row['name'] for _, row in candidates), 'DELETE SYNC COPIES')
    for path, row in candidates:
        node = row['node']
        script = with_values(
            r"""
runuser -u "$ACCOUNT" -- bash -seu -o pipefail -- "$COPY" "$DIGEST" <<'CLEAN_SYNC'
cd "$HOME"
journal=.local/state/linux-setup/repository-sync-private
test ! -s "$journal" && test ! -L "$journal" || exit 1
test ! -L "$1"
test -e "$1" || exit 0
test -O "$1" && test -d "$1/Linux" && test ! -L "$1/Linux" || exit 1
actual=$(tar --sort=name -cf - -C "$1" Linux | sha256sum)
test "${actual%% *}" = "$2"
rm -rf --one-file-system -- "$1/Linux"
rmdir -- "$1"
CLEAN_SYNC
""", ACCOUNT=remote.hosts[node]['user'], COPY=row['name'], DIGEST=row['digest']
        )
        remote.run(node, script)
        path.unlink()


######################################################################################################################################################
# synchronize 関数
# 登録済みmainのcommitを確定し、専用SSH鍵とknown_hostsで9台の資材を同じcommitへそろえる。
# @param  settings           : GitHubと接続先設定
# @param  home               : 専用鍵の場所
# @param  state              : 診断と接続状態の保存先
# @param  context            : 同期先の絶対パスとcommitを記録する辞書（任意）
# @return 同期したcommit
# @note   どのホストでも変更や別originがあれば停止し、旧ツリーは残す。
######################################################################################################################################################
def synchronize(settings, home, state, context=None):
    github = settings['github']
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{0,38}', github['owner']) or github['repo'] != 'Linux':
        raise SetupError('GitHubの対象が正しくありません')
    url = f"https://github.com/{github['owner']}/Linux.git"
    raw = command(['git', '-c', 'credential.helper=', 'ls-remote', '--exit-code', url, 'refs/heads/main']).stdout.decode().strip().split()
    if len(raw) != 2 or not re.fullmatch(r'[0-9a-f]{40}', raw[0]) or raw[1] != 'refs/heads/main':
        raise SetupError('mainの登録済みcommitを確認できません')
    hosts = load_hosts(settings, ['proxmox', 'control_plane', 'workers'])
    expected = {f'pve-0{i}' for i in range(1, 7)} | {'ubuntu-101', 'ubuntu-201', 'ubuntu-301'}
    if len(hosts) != 9 or {host['name'] for host in hosts} != expected:
        raise SetupError('合わせ直す対象は既知の9台だけです')
    connection = Connection(state, strict=True)
    connection.setup_key = home / '.ssh/id_ed25519'
    connection.known_hosts = home / '.ssh/known_hosts'
    # 現在の資材は最後に移動し、強制送信、リセット、データ削除は行わない。
    for host in sorted(hosts, key=lambda item: item['name'] == 'ubuntu-101'):
        script = with_values(SYNC, NODE=host['name'], URL=url, COMMIT=raw[0])
        if host['name'].startswith('pve-'):
            import shlex
            body = 'runuser -u ' + shlex.quote(host['user']) + " -- bash -s <<'LINUX_REPOSITORY_SYNC'\n" + script + '\nLINUX_REPOSITORY_SYNC\n'
            wrapper = "python3 /var/lib/linux-setup-baseline/runtime.py track <<'LINUX_MANAGED_OPERATION'\n" + body + 'LINUX_MANAGED_OPERATION\n'
            result = connection.with_sudo(host, wrapper)
            if result.returncode == 0:
                remember_copy(state, host['name'], result.stdout)
                refresh = 'set -eu\n[ "$(hostname -s)" = ' + shlex.quote(host['name']) + ' ]\nhome=$(getent passwd ' + shlex.quote(host['user']) + ' | cut -d: -f6)\nsource="$home/Linux/platforms/setup/teardown/host_baseline.py"\n' + 'test ! -L /var/lib/linux-setup-baseline/runtime.new\ntest -f "$source"; test ! -L "$source"\ninstall -m 600 "$source" /var/lib/linux-setup-baseline/runtime.new\nmv /var/lib/linux-setup-baseline/runtime.new /var/lib/linux-setup-baseline/runtime.py\n'
                result = connection.with_sudo(host, refresh)
        else:
            result = connection.with_key(host, script)
            if result.returncode == 0:
                remember_copy(state, host['name'], result.stdout)
        if result.returncode:
            from core.automation_runtime import record_output
            detail = record_output(result.stdout + '\n' + result.stderr, result.returncode)
            raise SetupError(host['name'] + ': 資材の合わせ直しを停止しました。' + detail)
        print(host['name'] + ': 登録済みcommitへ合わせ直しました', flush=True)
    target = home / 'Linux/platforms/setup/setup.sh'
    print(f"同期先 {raw[0]}。次は現在のフォルダを使わず、{target} を指定してください", flush=True)
    if context is not None:
        context.update(destination=str(target), announced=raw[0])
    return raw[0]


######################################################################################################################################################
# synchronize_bootstrap 関数
# 引き継ぎ前のpve-01で、構築計画と鍵を保ったままmainへ資材をそろえる。
# @param  settings           : GitHubの取得先設定
# @return なし
# @note   取得したcommitとmainが一致しなければ停止する。
######################################################################################################################################################
def synchronize_bootstrap(settings):
    owner = settings['github']['owner']
    if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9-]{0,38}', owner) or settings['github']['repo'] != 'Linux':
        raise SetupError('GitHubの対象が正しくありません')
    url = f'https://github.com/{owner}/Linux.git'
    raw = command(['git', '-c', 'credential.helper=', 'ls-remote', '--exit-code', url, 'refs/heads/main']).stdout.decode().split()
    if len(raw) != 2 or not re.fullmatch(r'[0-9a-f]{40}', raw[0]) or raw[1] != 'refs/heads/main':
        raise SetupError('登録済みmainを確認できません')
    # plan.json、検証済みの新しい鍵と完了記録は/root/Linuxの外に保管する。
    command(['python3', '/var/lib/linux-setup-baseline/runtime.py', 'track'], data=with_values(SYNC, NODE='pve-01', URL=url, COMMIT=raw[0]).encode())
    command(['install', '-m', '600', '/root/Linux/platforms/setup/teardown/host_baseline.py', '/var/lib/linux-setup-baseline/runtime.new'])
    command(['mv', '/var/lib/linux-setup-baseline/runtime.new', '/var/lib/linux-setup-baseline/runtime.py'])
    print('pve-01の資材を更新しました。plan.jsonと完了印を引き継いでproxmoxを再実行できます', flush=True)
    print(f'同期先 {raw[0]}。次は bash /root/Linux/platforms/setup/setup.sh proxmox を使ってください', flush=True)


######################################################################################################################################################
# main 関数
# pve-01の引き継ぎ前か管理VMかを判定し、確認入力と排他の後に資材の合わせ直しを実行する。
# @return なし
# @note   対象・パス・確認の不備はSetupError。
######################################################################################################################################################
def main():
    import fcntl
    if sys.argv[1:] not in ([], ['--yes']):
        raise SetupError('使用方法: setup.sh sync-repository [--yes]')
    settings = load_settings(ROOT / 'platforms/settings/settings_secret.yml')
    bootstrap = socket.gethostname().split('.')[0] == 'pve-01' and os.geteuid() == 0
    if bootstrap:
        if ROOT != Path('/root/Linux') or (Path('/root/linux-setup') / 'handed-over').exists():
            raise SetupError('pve-01の/root/Linuxで、引き継ぎ前だけ実行できます')
    else:
        require_controller(settings)
    if '--yes' not in sys.argv and (not sys.stdin.isatty() or input('登録済みmainへ資材を合わせ直す場合は yes: ') != 'yes'):
        raise SetupError('確認がないため停止しました')
    home = Path.home()
    state = Path('/root/linux-setup') if bootstrap else home / '.local/state/linux-setup'
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    configure_diagnostics(settings, state / 'logs')
    with (state / 'running.lock').open('a') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        pending = state / 'game-trial-cleanup.json'
        if pending.exists() or pending.is_symlink():
            raise SetupError('試験機904の回収後に資材を更新してください')
        if bootstrap:
            synchronize_bootstrap(settings)
        else:
            from maintenance import change_checks
            from maintenance.health_operations import security_notify
            from orchestrate import recover_generated
            recover_generated()
            context = change_checks.begin(settings, state, 'sync-repository')
            from security.node_guard_control import runtime_digest
            previous = runtime_digest()
            try:
                revision = synchronize(settings, home, state, context)
                command(['python3', '-B', '-m', 'maintenance.recovery_delivery', previous], cwd=HERE, timeout=21600)
            except BaseException:
                try:
                    security_notify(settings, 'sync-repository', 'FAILED')
                except Exception:
                    print('同期失敗の通知が未完了です', flush=True)
                change_checks.report(settings, state, 'sync-repository', False)
                raise
            try:
                security_notify(settings, 'sync-repository', 'END')
            except Exception:
                print('同期完了の通知が未完了です', flush=True)
            change_checks.refreshed(settings, state, context, lock, revision)


if __name__ == '__main__':
    try:
        main()
    except SetupError as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1)
    except (OSError, KeyError, ValueError):
        print('合わせ直しを停止しました。設定と直前の手順を確認してください', file=sys.stderr)
        raise SystemExit(1)
