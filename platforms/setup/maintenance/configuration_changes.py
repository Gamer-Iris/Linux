######################################################################################################################################################
# ファイル   : configuration_changes.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Apply routine settings while refusing topology, storage and identity changes."""
import hashlib
import ipaddress
import json
import re
import uuid

import yaml
import apps
from core.automation_runtime import private_write; from core.automation_runtime import configure_diagnostics
from backup.backup_cleanup import confirm
from backup.backup_operations import new_run; from backup.backup_operations import run_backup
from security.credentials import leaves; from security.credentials import distribute
from core.operations_runtime import Quiesce; from core.operations_runtime import Remote
from security.ssh_keys import SetupError; from security.ssh_keys import with_values




ALLOWED = re.compile(r'applications\.homepage\.settings_password|applications\.minecraft\.(public_ipv4|(operators|whitelist)(\.\d+)?)|appnotice\.(enabled|ip|username)|discord\.url|app_secrets\.monitoring\.discord_webhook_url|backup\.(keep_daily|keep_weekly|minimum_free_gib|auto_prune)|firewall\.pve-0[456]\.(allow|close)(\.\d+\.(port|protocol))?|safety\.protected_hosts(\.\d+\.(name|ip|probe_port))?')


######################################################################################################################################################
# changes 関数
# 許可項目の差を検証し、保護対象の削除や操作対象との重複を拒否する。
# @param  before             : 旧設定
# @param  after              : 新設定
# @return 値                  : 変更項目名の一覧。不正な構成変更はSetupError
######################################################################################################################################################
def changes(before, after):
    old, new = leaves(before), leaves(after)
    changed = sorted(key for key in set(old) | set(new) if old.get(key) != new.get(key))
    from security.security_settings import EXPIRY_FIELDS, errors as security_errors
    invalid = [key for key in changed if key not in EXPIRY_FIELDS and not ALLOWED.fullmatch(key)]
    if invalid:
        raise SetupError('通常の設定変更では変更できない項目: ' + ', '.join(invalid))
    from backup.backup_store import validate
    errors = apps.validate_app_settings(after) + validate(after) + security_errors(after)
    if errors:
        raise SetupError('変更後の設定が不正です: ' + ', '.join(errors))
    protected = after['safety']['protected_hosts']
    if not {row['name'] for row in before['safety']['protected_hosts']}.issubset(row['name'] for row in protected):
        raise SetupError('既存の保護対象を一覧から削除できません')
    if len({row['name'] for row in protected}) != len(protected):
        raise SetupError('保護対象の名前が重複しています')
    targets = {node['ip'] for group in after['nodes'].values() for node in group}
    for row in protected:
        try:
            address = str(ipaddress.IPv4Address(row['ip']))
        except (ValueError, KeyError):
            raise SetupError('保護対象のIPの書式が不正です') from None
        if address in targets or type(row.get('probe_port')) is not int or not 1 <= row['probe_port'] <= 65535:
            raise SetupError('保護対象と操作対象が重複しているか、確認portが不正です')
    return changed


######################################################################################################################################################
# firewall 関数
# pve-04〜06の待ち受けと保護先を確認し、自動復旧を備えた既存の共通処理でルールを入れ替える。
# @param  before             : 旧ルール
# @param  settings           : 新ルールと接続設定
# @param  staged             : VMの照合まで確定を待つ物理機の一覧
# @return なし
# @note   確認できないportや保護先の障害では停止する。
######################################################################################################################################################
def firewall(before, settings, *, staged=None):
    import proxmox
    from security.node_guard_control import management_sources, web_sources, legacy_web_sources
    remote = Remote(settings)
    builder = object.__new__(proxmox.Builder)

    ##################################################################################################################################################
    # ports 関数
    # 同じBuilderの計算処理で、新旧の追加許可・拒否ルールを求める。
    # @param  value              : 計算に使う設定
    # @param  host               : 対象ホスト
    # @return 値                  : 許可portと拒否portの組
    ##################################################################################################################################################
    def ports(value, host):
        builder.settings = value
        return builder.firewall_ports(host)
    pending = []
    for name in ('pve-04', 'pve-05', 'pve-06'):
        host = remote.hosts[name]
        allowed, closed = ports(settings, host)
        role = 'other' if name == 'pve-06' else 'physical'
        text = remote.run(name, 'ss -H -lntup\n', read_only=True).stdout.decode()
        unknown = proxmox.unapproved_listeners(text, role, allowed, closed)
        if unknown:
            pending.append(name + ': ' + ', '.join(unknown))
    if pending:
        raise SetupError('未確認の待ち受けport: ' + '; '.join(pending))
    prefix = 'match() { grep "$@"; }\n'
    for name in ('pve-04', 'pve-05', 'pve-06'):
        host = remote.hosts[name]
        allowed, closed = ports(settings, host)
        old_allowed, old_closed = ports(before, host)
        old_protected = before['safety']['protected_hosts']
        new_protected = settings['safety']['protected_hosts']
        probes = old_protected + [row for row in new_protected if row not in old_protected]
        if name in ('pve-04', 'pve-05'):
            remote.run(name, prefix + with_values(proxmox.PROTECTED_REACHABLE, PROTECTED=json.dumps(probes)), read_only=True)
        if staged is not None and name in staged:
            continue
        remove = r'''while read -r protocol port; do
    [ -z "$protocol" ] || ufw delete allow proto "$protocol" from "$LAN" to any port "$port" >/dev/null
done <<< "$OLD_ALLOWED"
while read -r protocol port; do
    [ -z "$protocol" ] || ufw delete deny proto "$protocol" from any to any port "$port" >/dev/null
done <<< "$OLD_CLOSED"
'''
        script = proxmox.FIREWALL.replace('ufw default deny incoming', remove + 'ufw default deny incoming')
        serialize = lambda values: '\n'.join(f'{protocol} {port}' for protocol, port in values)
        if staged is not None:
            remote.run(name, 'test ! -e /var/lib/linux-setup/ufw-before\n', read_only=True)
            staged.append(name)
        remote.run(
            name, prefix + with_values(
                script, LAN=settings['network']['lan_cidr'], ROLE='other' if name == 'pve-06' else 'physical',
                MANAGEMENT=management_sources(settings), WEB_SOURCES=web_sources(settings, name),
                WEB_LEGACY=legacy_web_sources(before, name),
                EXTRA_ALLOWED=serialize(allowed), EXTRA_CLOSED=serialize(closed), OLD_ALLOWED=serialize(old_allowed), OLD_CLOSED=serialize(old_closed)
            )
        )
        if name in ('pve-04', 'pve-05'):
            remote.run(name, prefix + with_values(proxmox.PROTECTED_REACHABLE, PROTECTED=json.dumps(probes)), read_only=True)
        if staged is None:
            remote.run(name, prefix + proxmox.FIREWALL_KEEP)


######################################################################################################################################################
# ufw_state 関数
# 同じ実行の確定済み控えと未確定の控えを区別し、稼働中の規則の照合値を返す。
######################################################################################################################################################
def ufw_state(remote, name, archive):
    script = '''cd /var/lib/linux-setup
if test -d "ufw-confirmed-$ARCHIVE"; then
    test ! -e ufw-before
    echo confirmed
elif test -d ufw-before; then
    echo staged
else
    echo old
fi
LC_ALL=C ufw status verbose
'''
    result = remote.run(name, with_values(script, ARCHIVE=archive), read_only=True)
    phase, _, rules = result.stdout.partition(b'\n')
    if phase not in (b'confirmed', b'staged', b'old') or not rules:
        raise SetupError('物理機の通信規則を確認できません: ' + name)
    return phase.decode(), hashlib.sha256(rules).hexdigest()


######################################################################################################################################################
# protected_rules 関数
# 物理機の自動復旧を残してVMを照合し、途中失敗時は変更した順の逆に戻す。
######################################################################################################################################################
def protected_rules(before, settings, plan, pending):
    import proxmox
    from backup.backup_store import RUN_PATTERN
    from security import node_guard_control as guard
    remote = Remote(settings)
    digest = guard.runtime_digest()
    archive = plan['run']
    if not re.fullmatch(RUN_PATTERN, archive):
        raise SetupError('設定変更の実行番号が不正です')
    saved = plan.get('protected-ufw')
    staged, confirmed, nodes = [], [], []
    if saved is None:
        guard.game_access(before, 'closed')
    else:
        guard.verify_service(settings)
        for name in guard.NODES:
            try:
                remote.run(name, guard.node_command(settings, name, 'closed', None, None), read_only=True)
            except SetupError:
                remote.run(name, guard.node_command(before, name, 'closed', None, None), read_only=True)
            else:
                nodes.append(name)
    previous = {}
    for name in ('pve-04', 'pve-05', 'pve-06'):
        phase, current = ufw_state(remote, name, archive)
        if saved is None:
            if phase != 'old':
                raise SetupError('前回の通信規則の変更が残っています: ' + name)
        elif current != saved[name]['old' if phase == 'old' else 'new']:
            raise SetupError('物理機の通信規則が設定変更の記録と違います: ' + name)
        previous[name] = current
        if phase != 'old':
            staged.append(name)
        if phase == 'confirmed':
            confirmed.append(name)
    if len(confirmed) == len(previous) and len(nodes) == len(guard.NODES):
        guard.game_access(settings, 'closed')
        return
    try:
        firewall(before, settings, staged=staged)
        # 最初のVMを確定する前に、物理機の新旧を同じ実行の記録に残す。
        progress = {}
        for name in staged:
            phase, current = ufw_state(remote, name, archive)
            if phase != ('confirmed' if name in confirmed else 'staged') or (saved is not None and current != saved[name]['new']):
                raise SetupError('変更後の通信規則を確認できません: ' + name)
            progress[name] = {'old': previous[name], 'new': current}
        if saved is None:
            plan['protected-ufw'] = progress
            private_write(pending, json.dumps(plan))
        for name in guard.NODES:
            if name in nodes:
                continue
            nodes.append(name)
            guard.reapply(settings, remote, digest, nodes=(name,))
        guard.game_access(settings, 'closed')
        keep = proxmox.FIREWALL_KEEP.replace('$(date +%Y%m%d%H%M%S)', archive)
        for name in staged:
            if name not in confirmed:
                remote.run(name, 'match() { grep "$@"; }\n' + keep)
    except (Exception, KeyboardInterrupt):
        failed = []
        rollback_vm = '''if test -f /etc/linux-node-guard/pending.json; then
    test "$(sha256sum /etc/linux-node-guard/runtime.py | cut -d ' ' -f1)" = "$DIGEST"
    python3 /etc/linux-node-guard/runtime.py rollback
    systemctl stop linux-node-guard-rollback.timer
fi
'''
        rollback_physical = '''cd /var/lib/linux-setup
if test -d "ufw-confirmed-$ARCHIVE"; then
    test ! -e ufw-before
    mv "ufw-confirmed-$ARCHIVE" ufw-before
fi
if test -d ufw-before; then
    bash ./restore-ufw.sh
    systemctl stop ufw-rollback.timer
fi
'''
        for name in reversed(nodes):
            try:
                remote.run(name, with_values(rollback_vm, DIGEST=digest))
                guard.reapply(before, remote, digest, nodes=(name,))
                remote.run(name, guard.node_command(before, name, 'closed', None, None), read_only=True)
            except Exception:
                failed.append(name)
        for name in reversed(staged):
            try:
                remote.run(name, with_values(rollback_physical, ARCHIVE=archive))
                if name in ('pve-04', 'pve-05'):
                    remote.run(name, with_values(proxmox.PROTECTED_REACHABLE, PROTECTED=json.dumps(before['safety']['protected_hosts'])), read_only=True)
            except Exception:
                failed.append(name)
        if failed:
            raise SetupError('旧規則の復帰を確認できません: ' + '、'.join(failed)) from None
        raise


######################################################################################################################################################
# approve_removals 関数
# 旧設定の位置を示して承認を求め、削除できる権限を保存済みのUUIDに限定する。
# @param  before             : 変更前の設定
# @param  settings           : 変更後の設定
# @param  state              : 状態の保存先
# @return 値                  : 一覧ごとの承認済みUUID
######################################################################################################################################################
def approve_removals(before, settings, state):
    old = before['applications']['minecraft']
    new = settings['applications']['minecraft']
    removed = {key: [name for name in old[key] if name not in new[key]] for key in ('operators', 'whitelist')}
    if not any(removed.values()):
        return {}
    path = state / 'minecraft/profiles.json'
    try:
        if path.is_symlink():
            raise ValueError()
        profiles = json.loads(path.read_bytes())
        identifiers = {name: str(uuid.UUID(profiles[name]['uuid'])) for name in old['whitelist']}
        if set(profiles) != set(identifiers) or len(set(identifiers.values())) != len(identifiers):
            raise ValueError()
    except (OSError, KeyError, TypeError, ValueError, AttributeError):
        raise SetupError('変更前の入場者と保存済みのUUIDを照合できません。削除しません') from None
    for key, names in removed.items():
        if names:
            print(key + ' から外す旧一覧の位置（先頭が1）: ' + ', '.join(str(old[key].index(name) + 1) for name in names), flush=True)
    confirm('旧設定の該当者を確認してください。両サーバーから指定の権限を外します。', 'REMOVE PLAYERS')
    return {key: [identifiers[name] for name in names] for key, names in removed.items()}


######################################################################################################################################################
# apply 関数
# 対話確認と旧設定のfull退避後、必要な通常設定だけを適用して原本を更新する。
# @param  settings           : 新設定
# @param  state              : 旧原本・中断記録の保存先
# @return なし
# @note   Minecraftの停止・復帰、通知、配布が成功してから完了にする。
######################################################################################################################################################
def apply(settings, state):
    baseline = state / 'current-settings.yml'
    if not baseline.is_file() or not (state / 'apps-ready').exists():
        raise SetupError('appsの完了記録がありません')
    before = yaml.safe_load(baseline.read_bytes())
    changed = changes(before, settings)
    pending = state / 'settings-pending.json'
    content = apps.SETTINGS.read_bytes()
    expected = hashlib.sha256(content).hexdigest()
    if not changed:
        if pending.exists():
            plan = json.loads(pending.read_text())
            completed = state / 'settings-complete.json'
            if (
                plan.get('sha256') != expected or not completed.is_file()
                or json.loads(completed.read_text()) != plan
            ):
                raise SetupError('設定変更の完了記録が一致しません。中断記録を残して停止しました')
            pending.unlink()
        print('通常設定の変更はありません', flush=True)
        return
    addresses = lambda value: {row['name']: row['ip'] for row in value['safety']['protected_hosts']}
    protected = addresses(before) != addresses(settings)
    if protected:
        from network import calico_pools, homepage_network, public_security
        from security.node_guard_control import stopping
        if stopping(state) or (state / 'published').exists() or (state / 'publication-test.json').exists():
            raise SetupError('保護先IPの変更前にunpublishで公開を閉じてください')
        apps.publication_closed(settings)
        if homepage_network.physical(settings) != homepage_network.registered(apps.ROOT):
            raise SetupError('保護先IPに合わせて管理用DNSと通信規則の資材を同期してください')
        dns = yaml.safe_load((apps.ROOT / homepage_network.DNS_PATH).read_bytes())
        if apps.resource('configmap', 'coredns', 'kube-system')['data']['Corefile'] != dns['data']['Corefile']:
            raise SetupError('管理用DNSの反映を確認できません')
        public_security.verify(settings)
        if settings.get('features', {}).get('cloudflare', True):
            calico_pools.live(settings)
    configure_diagnostics({'before': before, 'after': settings}, state / 'logs')
    if pending.exists():
        plan = json.loads(pending.read_text())
        if plan['sha256'] != expected:
            raise SetupError('設定変更の途中で内容が変わっています')
    else:
        print('変更する項目: ' + ', '.join(changed), flush=True)
        confirm('指定した項目を反映します。auto_prune=trueは専用保存先の保管数超過世代の削除への同意です。', 'APPLY SETTINGS')
        from core.operations_runtime import operation_origin
        plan = {'run': new_run(), 'origin': operation_origin(settings), 'sha256': expected, 'complete': []}
        plan['removals'] = approve_removals(before, settings, state)
        private_write(pending, json.dumps(plan))

    ##################################################################################################################################################
    # step 関数
    # 通常設定の反映が成功した段階を保存し、中断後は未完了部分から再開する。
    # @param  name               : 段階名
    # @param  action             : 実行処理
    # @return なし
    # @note   失敗した処理は完了扱いにしない。
    ##################################################################################################################################################
    def step(name, action):
        if name not in plan['complete']:
            action()
            plan['complete'].append(name)
            private_write(pending, json.dumps(plan))
    step('backup', lambda: run_backup(before, state, full=True, settings_content=baseline.read_bytes()))
    if protected:
        protected_rules(before, settings, plan, pending)
        step('protected-rules', lambda: None)
    elif any(key.startswith(('firewall.', 'safety.')) for key in changed):
        step('firewall', lambda: firewall(before, settings))
    if any(key.startswith('applications.minecraft.') for key in changed):
        from game.minecraft import minecraft_initial as minecraft
        work = state / 'operations' / plan['run']
        work.mkdir(mode=0o700, parents=True, exist_ok=True)
        quiet = Quiesce(settings, work, plan['run'], 'settings', namespaces=('minecraft',))
        if 'minecraft' not in plan['complete']:
            quiet.acquire()
            quiet.stop()
            minecraft.verify_volumes(state / 'minecraft')
            minecraft.maintenance_pod(owner=quiet)
            minecraft.configure_players(settings, removed=plan.get('removals'))
            from game.minecraft.bedrock_address import configure
            configure(settings)
            minecraft.maintenance_pod(owner=quiet)
            quiet.release_work_pod()
            quiet.resume(checks=lambda: (minecraft.verify_runtime(), minecraft.grant_permissions(settings)))
            step('minecraft', lambda: None)
    if any(key in ('discord.url', 'app_secrets.monitoring.discord_webhook_url') for key in changed):
        from security.application_secrets import apply as apply_secrets
        step('webhook', lambda: apply_secrets(settings))
    if 'discord.url' in changed:
        from maintenance.control_watch_setup import install
        step('watch', lambda: install(settings))
        from network.external_monitor import rotate
        step('monitor', lambda: rotate(settings, state))
    if 'applications.homepage.settings_password' in changed:
        from security.application_secrets import apply as apply_secrets
        step('homepage-password', lambda: apply_secrets(settings))
    step('distribute', lambda: distribute(settings, content))
    from maintenance.health_operations import notify
    step('notice', lambda: notify(settings, 'apply-settings', 'END'))
    private_write(state / 'minecraft/plan', hashlib.sha256(json.dumps({'minecraft': settings['applications']['minecraft'], 'databases': settings['databases']}, sort_keys=True).encode()).hexdigest())
    private_write(state / 'apps-ready', json.dumps({'settings_sha256': expected}))
    private_write(state / 'settings-complete.json', json.dumps(plan))
    private_write(baseline, content)
    pending.unlink()
    print('通常設定の反映が完了しました。operationsで新しい設定の復元検査を更新してください', flush=True)
