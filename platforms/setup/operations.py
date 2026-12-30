######################################################################################################################################################
# ファイル   : operations.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Single entry point for backup, verification and explicitly confirmed cleanup."""
import argparse
import getpass
import hashlib
import json
from pathlib import Path
import sys
import time

import yaml
from apps import SETTINGS, ROOT, verify_cluster
from core.automation_runtime import configure_diagnostics; from core.automation_runtime import load_settings; from core.automation_runtime import private_write; from core.automation_runtime import privileged; from core.automation_runtime import require_controller
from backup.backup_operations import current_full; from backup.backup_operations import run_backup; from backup.backup_operations import verify_restore; from backup.backup_operations import recover_backup
from security.ssh_keys import SetupError


######################################################################################################################################################
# timers 関数
# 運用完了印を条件とする日次・週次バックアップ、更新、稼働確認のsystemd timerを設定する。
# @param  settings           : sudo実行用設定
# @param  state              : 運用完了記録の保存先
# @return なし
# @note   各service終了時には中断バックアップの復帰も試す。
######################################################################################################################################################
def timers(settings, state):
    from security.ssh_login import install as install_login_monitor
    install_login_monitor(settings, state)
    from maintenance.control_watch_setup import install as install_watch
    from maintenance.recurring import observe
    started = time.time()
    install_watch(settings)
    observe(settings, state, 'watch', started=started, anchors={})
    from confirmation.run import confirmation_capture as capture
    capture.observe(capture.collect, settings, state)
    home = Path.home()
    script = ROOT / 'platforms/setup/setup.sh'
    if any(char in str(script) + str(home) for char in '\r\n"%'):
        raise SetupError('バックアップserviceのパスが正しくありません')
    from maintenance.schedules import JOBS
    for label, arguments, calendar in JOBS:
        timeout = '95min' if label == 'confirmation' else 'infinity'
        precision = 'AccuracySec=1s\n' if label == 'confirmation' else ''
        weekly = 'Environment=LINUX_WEEKLY_TIMER=1\n' if label == 'confirmation' else ''
        service = f'''[Unit]
Description=Linux production {label}
Wants=network-online.target
After=network-online.target
ConditionPathExists={state}/operations-ready
[Service]
Type=oneshot
User={getpass.getuser()}
Environment="HOME={home}"
Environment="PATH={home}/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
{weekly}ExecStart=/bin/bash "{script}" {arguments}
ExecStopPost=/bin/bash "{script}" recover-backup --resume
UMask=0077
TimeoutStartSec={timeout}
'''
        timer = f'''[Unit]
Description=Linux production {label} schedule
[Timer]
OnCalendar={calendar}
{precision}Persistent=true
[Install]
WantedBy=timers.target
'''
        for suffix, body in [('service', service), ('timer', timer)]:
            privileged(settings, ['install', '-m', '0644', '/dev/stdin', f'/etc/systemd/system/linux-{label}.{suffix}'], data=body.encode())
    privileged(settings, ['systemctl', 'daemon-reload'])
    privileged(settings, ['systemctl', 'enable', '--now', 'linux-backup-daily.timer', 'linux-backup-weekly.timer', 'linux-backup-minecraft.timer', 'linux-restore-monthly.timer', 'linux-operations-update.timer', 'linux-operations-health.timer', 'linux-confirmation.timer'])


######################################################################################################################################################
# recovery_service 関数
# 再起動後に読取りバックアップの中断状態を復帰させるserviceを登録する。
# @param  settings           : sudo実行用設定
# @param  state              : 共通入口の状態引数
# @return なし
# @note   serviceは失敗時に再試行する設定で有効化する。
######################################################################################################################################################
def recovery_service(settings, state):
    home = Path.home()
    script = ROOT / 'platforms/setup/setup.sh'
    if any(char in str(script) + str(home) for char in '\r\n"%'):
        raise SetupError('復帰serviceのパスが正しくありません')
    service = f'''[Unit]
Description=Recover interrupted read-only Linux backups
Wants=network-online.target
After=network-online.target
StartLimitIntervalSec=0
[Service]
Type=oneshot
User={getpass.getuser()}
Environment="HOME={home}"
Environment="PATH={home}/.local/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
ExecStart=/bin/bash "{script}" recover-backup --resume
Restart=on-failure
RestartSec=30
UMask=0077
TimeoutStartSec=infinity
[Install]
WantedBy=multi-user.target
'''
    privileged(settings, ['install', '-m', '0644', '/dev/stdin', '/etc/systemd/system/linux-backup-recover.service'], data=service.encode())
    privileged(settings, ['systemctl', 'daemon-reload'])
    privileged(settings, ['systemctl', 'enable', 'linux-backup-recover.service'])


######################################################################################################################################################
# verify_configuration 関数
# 初期設定済みの原本と比較し、運用の初期設定時だけ期限の変更も認める。
# @param  settings           : 現在の設定
# @param  state              : 原本と初期設定記録の保存先
# @param  expiry             : 認証情報の期限変更を検査して受け付ける場合は真
# @return なし
# @note   通常設定やパスワードの未反映変更は専用手順へ案内して停止する。
######################################################################################################################################################
def verify_configuration(settings, state, *, expiry=False):
    from security.credentials import leaves
    from core.transient_settings import FIELDS
    baseline = state / 'current-settings.yml'
    if not baseline.is_file() or not (state / 'apps-ready').is_file():
        raise SetupError('appsの初期設定を先に完了してください')
    before, after = leaves(yaml.safe_load(baseline.read_bytes())), leaves(settings)
    changed = {key for key in set(before) | set(after) if before.get(key) != after.get(key)}
    if expiry:
        from security.security_settings import EXPIRY_FIELDS, errors
        invalid = errors(settings)
        if invalid:
            raise SetupError('変更後の設定が不正です: ' + ', '.join(invalid))
        changed -= EXPIRY_FIELDS
    if changed - FIELDS:
        raise SetupError('初期設定後の変更が残っています。パスワードはrotate-passwords、通常設定はapply-settingsで先に反映してください')


######################################################################################################################################################
# initialize 関数
# 版の提案用の認証、fullバックアップ、復元検査、資源ワールドの基準をそろえてから定期運用を開始する。
# @param  settings           : 運用設定
# @param  state              : 状態保存先
# @return なし
# @note   同じ設定で検査済みならtimerの確認だけを行う。
######################################################################################################################################################
def initialize(settings, state):
    verify_configuration(settings, state, expiry=True)
    if not (settings['github'].get('token') or '').strip():
        raise SetupError('github.tokenにLinux用の既存の構築用PATを記入し、./setup.sh operationsを再実行してください')
    from backup.monthly_restore import consent
    consent(state, ask=True)
    from bootstrap.github_environment import ensure_all
    ensure_all(settings)
    from versions.proposal_setup import install
    install(settings, state)
    from network.external_monitor import install as install_monitor
    install_monitor(settings, state)
    from security.github_rules import verify_operations
    verify_operations(settings)
    expected = hashlib.sha256(SETTINGS.read_bytes()).hexdigest()
    ready = state / 'operations-ready'
    evidence = state / 'restore-verified.json'
    run = current_full(settings, state, expected)
    if (
        run and evidence.exists() and json.loads(evidence.read_text()).get('run') == run
        and ready.exists() and json.loads(ready.read_text())['settings_sha256'] == expected
        and json.loads(evidence.read_text()).get('settings_sha256') == expected
    ):
        timers(settings, state)
        prune_host_copies(settings)
        from bootstrap.automation_gate import update
        update(settings, 'production')
        (state / 'confirmation-maintenance.json').unlink(missing_ok=True)
        print('運用の初期設定は完了済みです。定期実行の設定を確認しました', flush=True)
        return
    # バックアップ完了後に検証が中断したら、完了済みの世代を再利用する。
    # 同じ予約IDで試験用VMを重複して作成しない。
    run = run or run_backup(settings, state, full=True)
    verify_restore(settings, state, run)
    from game.minecraft.minecraft_resources import run as resource_baseline
    resource_baseline(settings, state)
    private_write(state / 'current-settings.yml', SETTINGS.read_bytes())
    private_write(state / 'apps-ready', json.dumps({'settings_sha256': expected}))
    private_write(ready, json.dumps({'settings_sha256': expected, 'run': run}))
    timers(settings, state)
    prune_host_copies(settings)
    from bootstrap.automation_gate import update
    update(settings, 'production')
    (state / 'confirmation-maintenance.json').unlink(missing_ok=True)
    print('運用の初期設定と復元検査が完了しました。定期バックアップを有効にしました', flush=True)


######################################################################################################################################################
# main 関数
# 引数の組み合わせを検証して運用を呼び、失敗時は設定原本も使って通知を試す。
# @return なし
# @note   通知も失敗しても元の例外を保って停止する。
######################################################################################################################################################
def main():
    import fcntl
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('upgrade', 'restore-monthly', 'security-inventory', 'reboot-vms', 'update-containerd', 'operations', 'backup', 'backup-minecraft', 'recover-backup', 'update-reboots', 'apply-settings', 'restore-verify', 'restore-apps', 'cleanup-restore', 'cleanup-retired-backups', 'prune-backups', 'cleanup-initial', 'rotate-passwords', 'update', 'health', 'resource-baseline', 'refresh-resource', 'cleanup-resource', 'minecraft-start', 'minecraft-stop'))
    parser.add_argument('--full', action='store_true')
    parser.add_argument('--run')
    parser.add_argument('--source-cluster')
    parser.add_argument('--scheduled', action='store_true')
    parser.add_argument('--resume', action='store_true')
    args = parser.parse_args()
    if args.full and args.action != 'backup' or args.run and args.action not in ('restore-verify', 'restore-apps', 'cleanup-restore', 'cleanup-resource'):
        raise SetupError('この手順では指定したoptionは使えません')
    if args.scheduled and args.action not in ('restore-monthly', 'update', 'backup', 'backup-minecraft', 'health') or args.resume and args.action not in ('update', 'reboot-vms', 'recover-backup'):
        raise SetupError('この手順ではscheduledまたはresumeを指定できません')
    if args.source_cluster and args.action not in ('restore-apps', 'cleanup-retired-backups'):
        raise SetupError('この入口ではsource-clusterを指定できません')
    if args.action == 'restore-apps' and args.source_cluster and not args.run:
        raise SetupError('旧クラスタの復元にはrunを指定してください')
    if args.action == 'cleanup-retired-backups' and not args.source_cluster:
        raise SetupError('削除する旧クラスタのsource-clusterを指定してください')
    settings = None
    try:
        settings = load_settings(SETTINGS)
        run_operation(args, settings)
    except Exception as error:
        from maintenance.health_operations import notify
        try:
            if settings is None:
                settings = load_settings(Path.home() / '.local/state/linux-setup/current-settings.yml')
            if not getattr(error, 'failure_sent', False):
                notify(settings, getattr(error, 'operation_action', args.action), 'FAILED')
        except Exception:
            print('失敗通知も送信できませんでした。元の失敗を保持して停止します', file=sys.stderr)
        raise


# 退避と復旧には試験機の回収を前提としない。
TRIAL_BLOCKED = {'update', 'upgrade', 'update-containerd', 'update-reboots', 'refresh-resource', 'restore-monthly', 'restore-verify', 'restore-apps'}


######################################################################################################################################################
# trial_pending 関数
# 試験機の回収と通知が失敗しても本番の処理結果を保つ。
######################################################################################################################################################
def trial_pending(settings, state, action):
    path = state / 'game-trial-cleanup.json'
    if not (path.exists() or path.is_symlink()):
        return
    blocked = action in TRIAL_BLOCKED
    reason = '試験機904の回収が残っています'
    if blocked or action in ('health', 'recover-backup'):
        try:
            from confirmation.game.trial_control import recover
            recover(settings, state)
            return
        except Exception:
            if not (path.exists() or path.is_symlink()):
                reason = '試験機904は回収済みです。H01-03の構成を確認してください'
                blocked = False
            else:
                reason = '試験機904の回収を延期しました。101の配置、pve-01と所有記録を確認してください'
    print(reason, file=sys.stderr)
    try:
        from maintenance.health_operations import security_notify
        security_notify(settings, 'health', 'WARNING', reason)
    except Exception:
        print('試験機の警告を送信できませんでした', file=sys.stderr)
    if blocked:
        raise SetupError(reason)


######################################################################################################################################################
# run_operation 関数
# 管理ノードで共通ロックを取り、成功失敗のどちらでも一時keyringとmountを片付ける。
# @param  args               : 検証済み引数
# @param  settings           : 運用設定
# @return なし
# @note   後片付け失敗も正常終了として扱わない。
######################################################################################################################################################
def run_operation(args, settings):
    require_controller(settings)
    state = Path.home() / '.local/state/linux-setup'
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    configure_diagnostics(settings, state / 'logs')
    import os
    if args.action == 'recover-backup' and args.resume and os.getenv('LINUX_WEEKLY_TIMER') == '1' and os.getenv('SERVICE_RESULT') == 'success':
        if not any((state / name).exists() for name in ('backup-pending.json', 'minecraft-backup-pending.json')):
            return
    path = state / 'running.lock'
    nested = args.action in ('minecraft-stop', 'minecraft-start') and os.getenv('LINUX_MAINTENANCE_LOCK') == '9'
    if nested and not os.path.samestat(os.fstat(9), path.stat()):
        raise SetupError('保守の排他が一致しません')
    with (os.fdopen(os.dup(9), 'a') if nested else path.open('a')) as lock:
        from core.operation_lock import acquire
        acquire(lock, scheduled=args.scheduled or args.resume)
        try:
            if args.action != 'operations':
                settings = load_settings(SETTINGS)
            if (args.scheduled or args.resume) and args.action not in ('health', 'recover-backup'):
                from maintenance.deferred import scheduled
                if scheduled(settings, state, args.action):
                    args.resume = True
                    args.scheduled = False
            from maintenance.deferred import LEDGER, completed, drain
            from maintenance.recovery_guest import displaced, maintenance
            pending = (state / LEDGER).is_file() and not displaced() and not maintenance()
            replay = pending and args.action == 'health'
            if args.action in TRIAL_BLOCKED or replay:
                trial_pending(settings, state, args.action)
            try:
                started = time.time()
                restarting = replay and drain(settings, state, execute_locked, resume_only=True) is False
                outcome = False if restarting else execute_locked(args, settings, state)
                if outcome is not False and pending:
                    if (args.action != 'backup' or args.full) and (args.action != 'health' or args.scheduled):
                        completed(state, args.action, started)
                    if replay:
                        drain(settings, state, execute_locked)
            finally:
                if args.action not in TRIAL_BLOCKED and not replay:
                    trial_pending(settings, state, args.action)
        except Exception:
            try:
                cleanup_operation(settings)
            except Exception:
                print('後片付けも失敗しました。元の失敗を保持して停止します', file=sys.stderr)
            raise
        else:
            cleanup_operation(settings)
    if args.action == 'health' and args.scheduled:
        from maintenance.weekly import reschedule
        reschedule(settings, state)


######################################################################################################################################################
# cleanup_operation 関数
# 復旧用agentと一時鍵を閉じ、専用SMB mountを解除する。
# @param  settings           : 保存先設定
# @return なし
# @note   鍵の後片付けが失敗してもmount解除を試す。
######################################################################################################################################################
def cleanup_operation(settings):
    from backup.backup_store import unmount_store; from backup.backup_store import close_recovery_keyrings
    try:
        close_recovery_keyrings()
    finally:
        unmount_store(settings)


######################################################################################################################################################
# execute_locked 関数
# 中断バックアップの復帰、他の保守の排他、クラスタ検証を済ませて開始・完了を通知する。
# @param  args               : 運用引数
# @param  settings           : 現在の設定
# @param  state              : 記録先
# @return なし
# @note   再開時だけクラスタの復帰を一定時間待つ。
######################################################################################################################################################
def execute_locked(args, settings, state):
    if args.action == 'health' and getattr(args, 'scheduled', False):
        from maintenance.schedules import observe
        observe(settings, state, 'ssh-logins')
    if args.action != 'recover-backup':
        recovery_service(settings, state)
    from game.minecraft.minecraft_backup import recover as recover_minecraft
    recover_minecraft(state)
    pending = state / 'backup-pending.json'
    recovered = pending.exists()
    interrupted = recovered and json.loads(pending.read_text()).get('host') in ('pve-02', 'pve-03')
    recover_backup(settings, state)
    from backup import degraded
    if interrupted:
        degraded.failed(settings, state)
    try:
        host = degraded.controller_host(settings) if args.action in ('backup', 'backup-minecraft') else None
    except Exception as error:
        if args.action != 'backup-minecraft':
            if args.action == 'backup':
                error.failure_sent = degraded.failed(settings, state)
            raise
        host = None
    moved = host in ('pve-02', 'pve-03') or (args.action == 'backup-minecraft' and host is None)
    if recovered:
        if moved or interrupted:
            degraded.notice(settings, state, 'backup', 'RECOVERED')
        else:
            from maintenance.health_operations import notify
            notify(settings, 'backup', 'RECOVERED')
    if args.action == 'recover-backup':
        return
    monthly = (state / 'monthly-restore-pending.json').exists()
    cleanup = monthly and args.scheduled and args.action in ('backup', 'backup-minecraft')
    if monthly and not cleanup and args.action not in ('restore-monthly', 'health'):
        raise SetupError('中断した保守処理を先に同じ手順で再開してください')
    for filename, allowed in [
        ('upgrade-pending.json', ('upgrade', 'update-containerd', 'health')),
        ('reboot-vms-pending.json', ('reboot-vms', 'health')), ('containerd-pending.json', ('update-containerd', 'health')), ('settings-pending.json', ('apply-settings',)), ('update-pending.json', ('update', 'health')), ('credentials-pending.json', ('rotate-passwords',)),
        ('minecraft/configuration-pending.json', ('health',)),
        ('resources-pending.json', ('operations', 'resource-baseline', 'refresh-resource')),
        ('resource-cleanup-pending.json', ('cleanup-resource',)),
        ('restore-pending.json', ('restore-apps',)), ('minecraft-control.json', ('minecraft-start', 'minecraft-stop', 'health'))
    ]:
        if moved and host in ('pve-02', 'pve-03') and filename in ('update-pending.json', 'reboot-vms-pending.json'):
            continue
        if (state / filename).exists() and args.action not in allowed:
            raise SetupError('中断した保守処理を先に同じ手順で再開してください')
    if moved:
        return degraded.scheduled(settings, state, args.action, host)
    # workerの停止でクラスタの照合が失敗する前に両機を調べる。
    if args.action == 'health':
        from maintenance.control_watch_setup import healthy
        try:
            healthy(settings, state=state)
        except Exception:
            print('見張りの稼働確認が未完了です。ほかの確認を続けます', flush=True)
    for attempt in range(120 if args.resume else 1):
        try:
            verify_cluster(settings, state, require_workers=args.action != 'minecraft-stop')
            break
        except SetupError:
            if not args.resume or attempt == 119:
                raise
            time.sleep(5)
    if cleanup:
        from maintenance.deferred import finish_monthly
        finish_monthly(settings, state)
    from maintenance.health_operations import notify
    notify(settings, args.action, 'START')
    started = time.time()
    from maintenance import change_checks
    context = change_checks.begin(settings, state, args.action, resume=args.resume)
    if context is not None and args.action in ('restore-verify', 'restore-apps'):
        context['source_run'] = args.run
        context['source_uid'] = args.source_cluster
    try:
        completed = dispatch(args, settings, state)
    except BaseException:
        if context is not None:
            change_checks.report(settings, state, args.action, False)
        raise
    if completed is not False:
        if args.action in ('update', 'reboot-vms'):
            from maintenance.deferred import completed as finish_deferred
            finish_deferred(state, args.action, started)
        try:
            notify(settings, args.action, 'END')
        finally:
            if context is not None:
                change_checks.finish(settings, state, context)
    return completed


######################################################################################################################################################
# dispatch 関数
# 検証済みの操作名を担当モジュールへ渡し、定期更新直後の重複退避を抑える。
# @param  args               : 操作とoption
# @param  settings           : 運用設定
# @param  state              : 状態保存先
# @return 値 : 更新処理の継続状態、それ以外はNone。Falseなら共通入口は完了通知を送らない
######################################################################################################################################################
def dispatch(args, settings, state):
    if args.action == 'upgrade':
        from versions.upgrade import run
        run(settings, state)
    elif args.action == 'restore-monthly':
        from backup.monthly_restore import run
        run(settings, state)
    elif args.action == 'security-inventory':
        from security.security_inventory import collect
        collect(settings, state)
    elif args.action == 'recover-backup':
        recover_backup(settings, state)
    elif args.action == 'reboot-vms':
        from maintenance.reboot_virtual_machines import reboot
        return reboot(settings, state, resume=args.resume)
    elif args.action == 'update-reboots':
        from maintenance.update_operations import waiting_reboots
        waiting_reboots(settings, state)
    elif args.action == 'apply-settings':
        from maintenance.configuration_changes import apply
        apply(settings, state)
    elif args.action == 'cleanup-retired-backups':
        from backup.backup_retired import cleanup
        cleanup(settings, state, args.source_cluster)
    elif args.action == 'cleanup-resource':
        from game.minecraft.minecraft_resources import cleanup
        cleanup(settings, state, args.run)
    elif args.action == 'restore-apps':
        from backup.restore_applications import restore
        restore(settings, state, args.run, args.source_cluster)
    elif args.action in ('minecraft-start', 'minecraft-stop'):
        from game.minecraft.minecraft_control import control
        control(settings, state, start=args.action == 'minecraft-start')
    elif args.action in ('resource-baseline', 'refresh-resource'):
        from game.minecraft.minecraft_resources import run
        run(settings, state, refresh=args.action == 'refresh-resource')
    elif args.action == 'update-containerd':
        if (state / 'containerd-pending.json').exists():
            from versions.containerd_upgrade import upgrade
            upgrade(settings, state)
        else:
            from versions.upgrade import run
            run(settings, state)
    elif args.action == 'update':
        from maintenance.update_operations import update
        return update(settings, state, scheduled=args.scheduled, resume=args.resume)
    elif args.action == 'health':
        from confirmation.run.confirmation_automatic import watch, history
        from confirmation.run import confirmation_capture as capture
        if (state / 'cluster-uid').is_file():
            capture.observe(capture.collect, settings, state)
        badge_runs = None
        if args.scheduled:
            from maintenance.recurring import observe
            from maintenance.result_recovery import recover
            observe(settings, state, 'health')
            badge_runs = recover(settings, state)
        from maintenance.schedules import deadline, required_since
        try:
            now = time.time()
            if now >= deadline(now) and (history(settings, state).get('last_weekly') or 0) < required_since(now):
                print('期限を過ぎた週次確認に成功記録がありません。外部監視の通知対象です', flush=True)
        except Exception:
            print('週次確認の記録と再送を確認できません', flush=True)
        try:
            watch(settings, state, badge_runs)
        except Exception:
            print('定期確認の監視が未完了です', flush=True)
        from maintenance.health_operations import check
        from security.security_health import check as check_security
        measurement = {}
        try:
            check(settings, state, measurement=measurement)
        except Exception:
            try:
                check_security(settings, state)
            except Exception:
                print('セキュリティの期限確認と通知も未完了です。稼働確認の失敗を保持します', flush=True)
            raise
        else:
            check_security(settings, state)
        from maintenance.recovery_guest import displaced
        if displaced():
            return
        from versions.version_health import check as check_versions
        check_versions(settings, state)
        if args.scheduled:
            from maintenance.periodic_maintenance import run
            run(settings)
            from maintenance.schedules import completed
            completed(state, 'health')
        capture.observe(capture.home_sample, settings, state, measurement.get('healthy_at'))
        if measurement.get('healthy_at'):
            capture.observe(capture.starts, settings, state, measurement['healthy_at'])
    elif args.action == 'rotate-passwords':
        from security.credentials import rotate
        rotate(settings, state)
    elif args.action == 'operations':
        initialize(settings, state)
    elif args.action == 'backup-minecraft':
        from game.minecraft.minecraft_backup import backup
        backup(settings, state)
    elif args.action == 'backup':
        from maintenance.update_operations import redundant_backup
        full = args.full or not current_full(settings, state)
        if not (args.scheduled and not full and redundant_backup(state)):
            run_backup(settings, state, full=full)
    elif args.action == 'restore-verify':
        generation = args.run or current_full(settings, state) or run_backup(settings, state, full=True)
        latest = state / 'latest-degraded-backup'
        if args.run and latest.is_file() and not latest.is_symlink() and args.run == latest.read_text().strip():
            verify_restore(settings, state, generation, degraded_test=True)
        elif args.run:
            verify_restore(settings, state, generation, allow_apps=True)
        else:
            verify_restore(settings, state, generation)
    else:
        from backup import backup_cleanup
        if args.action == 'cleanup-restore':
            backup_cleanup.restore_check(settings, state, args.run)
        elif args.action == 'cleanup-initial':
            backup_cleanup.initial(settings, state)
        else:
            backup_cleanup.prune(settings, state)


######################################################################################################################################################
# prune_host_copies 関数
# 運用の初期設定完了後、物理機の前世代の復旧控えを回収する。
######################################################################################################################################################
def prune_host_copies(settings):
    from core.operations_runtime import Remote
    remote = Remote(settings)
    for name in sorted(remote.hosts):
        if name.startswith('pve-'):
            remote.run(name, 'python3 /var/lib/linux-setup-baseline/runtime.py prune-copies\n')


if __name__ == '__main__':
    try:
        main()
    except SetupError as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1)
    except (OSError, ValueError, KeyError):
        print('運用処理を停止しました。秘密を含む詳細は表示しません。中断した手順を同じ指定で再実行してください', file=sys.stderr)
        raise SystemExit(1)
