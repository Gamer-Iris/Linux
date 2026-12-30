######################################################################################################################################################
# ファイル   : test_legacy_cron.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import contextlib
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

import yaml
from teardown import host_baseline as baseline
import proxmox

ROOT = Path(__file__).resolve().parents[4]


######################################################################################################################################################
# LegacyCronTestsクラス
# 旧cronの除去・停止・再試行を、実機へ接続せずに確認する。
######################################################################################################################################################
class LegacyCronTests(unittest.TestCase):
    ##################################################################################################################################################
    # harnessメソッド
    # OSファイルとcronのコマンドだけを、独立した一時フォルダへ代替する。
    ##################################################################################################################################################
    def harness(self, root, stack, active='active', fail=False, busy=False):
        state = root / 'state'
        state.mkdir()
        spool = root / 'var/spool/cron/crontabs'
        spool.mkdir(parents=True)
        (root / 'etc').mkdir()
        (root / 'etc/machine-id').write_text('fixture-machine')
        original = '#Ansible: update\n0 1 * * * /home/fixture/Linux/platforms/scripts/update.sh\n0 4 * * * /keep/backup\n'
        for user in ('root', 'pve-04'):
            (spool / user).write_text(original)
        before = dict(name='pve-04', username='pve-04', machine_id='fixture-machine', generation='fixture', paths=[str(spool / user) for user in ('root', 'pve-04')])
        (state / 'before.json').write_text(json.dumps(before))
        calls, service = [], {'active': active}

        ##############################################################################################################################################
        # run 関数
        # 起動状態とcrontabの読取りを再現し、実行順を記録する。
        ##############################################################################################################################################
        def run(args, accepted=(0,)):
            calls.append(args)
            if args[:2] == ['systemctl', 'is-active']:
                return service['active']
            if args[:2] == ['systemctl', 'show']:
                return 'process' if '--property=KillMode' in args else ''
            if args[:2] == ['systemctl', 'stop']:
                service['active'] = 'inactive'
            elif args[:2] == ['systemctl', 'start']:
                service['active'] = 'active'
            elif args[0] == 'crontab':
                return (spool / args[2]).read_text()
            return ''

        ##############################################################################################################################################
        # write 関数
        # 停止中にだけcrontabを書き換え、失敗の終了コードも再現する。
        ##############################################################################################################################################
        def write(args, **kwargs):
            calls.append(args)
            self.assertEqual('inactive', service['active'])
            if not fail:
                (spool / args[2]).write_text(kwargs['input'])
            return Mock(returncode=int(fail))

        ##############################################################################################################################################
        # check_jobs 関数
        # 旧ジョブの残存を、cronの停止後に検出する。
        ##############################################################################################################################################
        def check_jobs():
            calls.append(['check-jobs'])
            if service['active'] == 'inactive':
                self.assertFalse(any(baseline.legacy_cron_line(line) for path in spool.iterdir() for line in path.read_text().splitlines()))
            if busy:
                raise baseline.LegacyJobsBusy('busy')

        stack.enter_context(patch.object(baseline, 'Path', side_effect=lambda value: root / str(value).lstrip('/')))
        stack.enter_context(patch.object(baseline, 'STATE', state))
        stack.enter_context(patch.object(baseline.socket, 'gethostname', return_value='pve-04'))
        stack.enter_context(patch.object(baseline, 'run', side_effect=run))
        stack.enter_context(patch.object(baseline.subprocess, 'run', side_effect=write))
        stack.enter_context(patch.object(baseline, 'active_legacy_jobs', side_effect=check_jobs))
        stack.enter_context(patch.object(baseline.time, 'sleep'))
        stack.enter_context(patch.object(baseline.time, 'monotonic', side_effect=range(0, 100000, 1801)))
        checkpoint = stack.enter_context(patch.object(baseline, 'checkpoint'))
        return state, spool, calls, service, checkpoint

    ##################################################################################################################################################
    # test_removal_preserves_other_jobs_and_reexecutionメソッド
    # 旧行だけを消し、再実行では再書込みせず、元のサービスを動かす。
    ##################################################################################################################################################
    def test_removal_preserves_other_jobs_and_reexecution(self):
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
            state, spool, calls, service, checkpoint = self.harness(Path(temp), stack)
            baseline.quiesce_cron()
            writes = sum(args[0] == 'crontab' and args[-1] == '-' for args in calls)
            self.assertEqual(2, writes)
            for path in spool.iterdir():
                self.assertEqual('0 4 * * * /keep/backup\n', path.read_text())
            self.assertLess(calls.index(['check-jobs']), calls.index(['systemctl', 'stop', 'cron']))
            stopped = calls.index(['systemctl', 'stop', 'cron'])
            self.assertIn(['check-jobs'], calls[stopped + 1:])
            self.assertLess(calls.index(['check-jobs']), calls.index(['systemctl', 'start', 'cron']))
            self.assertEqual('active', service['active'])
            self.assertFalse((state / 'cron-pending.json').exists())
            baseline.quiesce_cron()
            self.assertEqual(writes, sum(args[0] == 'crontab' and args[-1] == '-' for args in calls))
            self.assertEqual(1, checkpoint.call_count)
            self.assertEqual(1, calls.count(['systemctl', 'stop', 'cron']))

    ##################################################################################################################################################
    # test_failure_blocks_build_but_restores_cronメソッド
    # 除去失敗と既存ジョブ実行中では停止し、無関係なcronを停止したままにしない。
    ##################################################################################################################################################
    def test_failure_blocks_build_but_restores_cron(self):
        for fail, busy in ((True, False), (False, True)):
            with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
                _, _, _, service, checkpoint = self.harness(Path(temp), stack, fail=fail, busy=busy)
                with self.assertRaises(ValueError):
                    baseline.quiesce_cron()
                self.assertEqual('active', service['active'])
                self.assertEqual(0 if busy else 1, checkpoint.call_count)

    ##################################################################################################################################################
    # test_interruption_retains_restart_intentメソッド
    # 停止直後の中断から再実行しても、元から動いていたcronを再開する。
    ##################################################################################################################################################
    def test_interruption_retains_restart_intent(self):
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
            state, _, _, service, _ = self.harness(Path(temp), stack, active='inactive')
            (state / 'cron-pending.json').write_text(json.dumps({'generation': 'fixture', 'restart': True}))
            baseline.quiesce_cron()
            self.assertEqual('active', service['active'])

    ##################################################################################################################################################
    # test_foreign_job_and_missing_baseline_are_not_modifiedメソッド
    # 対象外のcronや控えの欠落を検出したら、削除もservice停止もしない。
    ##################################################################################################################################################
    def test_foreign_job_and_missing_baseline_are_not_modified(self):
        for foreign in (False, True):
            with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
                state, spool, calls, _, _ = self.harness(Path(temp), stack)
                if foreign:
                    (spool / 'unmanaged').write_text('* * * * * /legacy/minecraft_cron1.sh\n')
                else:
                    before = json.loads((state / 'before.json').read_text())
                    before['paths'] = []
                    (state / 'before.json').write_text(json.dumps(before))
                with self.assertRaises(ValueError):
                    baseline.quiesce_cron()
                self.assertFalse(calls)

    ##################################################################################################################################################
    # test_unsafe_stop_and_wrong_host_are_rejectedメソッド
    # 他ジョブを殺す停止方式・独自hook・別機器の記録を変更前に拒否する。
    ##################################################################################################################################################
    def test_unsafe_stop_and_wrong_host_are_rejected(self):
        for issue in ('kill-mode', 'stop-hook', 'identity', 'reboot-job'):
            with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
                state, _, calls, _, _ = self.harness(Path(temp), stack)
                original = baseline.run.side_effect

                ######################################################################################################################################
                # command 関数
                # 危険な停止設定だけを返し、ほかの応答は通常の模擬に任せる。
                ######################################################################################################################################
                def command(args, accepted=(0,)):
                    if issue == 'kill-mode' and '--property=KillMode' in args:
                        return 'control-group'
                    if issue == 'stop-hook' and '--property=ExecStop' in args:
                        return 'custom-stop'
                    return original(args, accepted)

                baseline.run.side_effect = command
                if issue == 'identity':
                    before = json.loads((state / 'before.json').read_text())
                    before['name'] = 'other'
                    (state / 'before.json').write_text(json.dumps(before))
                if issue == 'reboot-job':
                    (Path(temp) / 'var/spool/cron/crontabs/root').write_text('@reboot /keep/job\n* * * * * /old/minecraft_cron1.sh\n')
                with self.assertRaises(ValueError):
                    baseline.quiesce_cron()
                self.assertFalse(any(args[:2] == ['systemctl', 'stop'] or args[0] == 'crontab' and args[-1] == '-' for args in calls))

    ##################################################################################################################################################
    # test_restart_failure_keeps_recovery_recordメソッド
    # cronの再開に失敗した場合は完了扱いにせず、再試行用記録を残す。
    ##################################################################################################################################################
    def test_restart_failure_keeps_recovery_record(self):
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
            state, _, _, _, checkpoint = self.harness(Path(temp), stack)
            original = baseline.run.side_effect

            ##########################################################################################################################################
            # command 関数
            # serviceの再開だけを失敗させる。
            ##########################################################################################################################################
            def command(args, accepted=(0,)):
                if args[:2] == ['systemctl', 'start']:
                    raise ValueError('restart failed')
                return original(args, accepted)

            baseline.run.side_effect = command
            with self.assertRaises(ValueError):
                baseline.quiesce_cron()
            self.assertTrue(json.loads((state / 'cron-pending.json').read_text())['restart'])
            self.assertTrue((state / 'checkpoint-pending.json').exists())
            checkpoint.assert_not_called()
            baseline.run.side_effect = original
            baseline.quiesce_cron()
            self.assertFalse((state / 'cron-pending.json').exists())

    ##################################################################################################################################################
    # test_finished_process_race_is_ignoredメソッド
    # 消えたprocessだけを無視し、権限不足は素通ししない。
    ##################################################################################################################################################
    def test_finished_process_race_is_ignored(self):
        with tempfile.TemporaryDirectory() as temp:
            proc = Path(temp)
            (proc / '100').mkdir()
            (proc / '100/status').write_text('PPid:\t0\n')
            (proc / '200').mkdir()
            for error in (FileNotFoundError, ProcessLookupError):
                with patch.object(baseline.os, 'getpid', return_value=100), patch.object(Path, 'read_bytes', side_effect=error):
                    baseline.active_legacy_jobs(proc)
            with patch.object(baseline.os, 'getpid', return_value=100), patch.object(Path, 'read_bytes', side_effect=PermissionError), self.assertRaises(PermissionError):
                baseline.active_legacy_jobs(proc)

    ##################################################################################################################################################
    # test_wait_has_deadline_and_continues_after_completionメソッド
    # 短いジョブは自動で待ち、長いジョブは上限で構築を止める。
    ##################################################################################################################################################
    def test_wait_has_deadline_and_continues_after_completion(self):
        with patch.object(baseline, 'active_legacy_jobs', side_effect=[baseline.LegacyJobsBusy(), None]) as jobs, patch.object(baseline.time, 'sleep') as sleep, patch.object(baseline.time, 'monotonic', side_effect=[0, 1]):
            baseline.wait_legacy_jobs()
            self.assertEqual(2, jobs.call_count)
            sleep.assert_called_once_with(10)
        for limit in (30, 1800):
            with patch.object(baseline, 'active_legacy_jobs', side_effect=baseline.LegacyJobsBusy), patch.object(baseline.time, 'monotonic', side_effect=[0, limit]), self.assertRaises(ValueError):
                baseline.wait_legacy_jobs(limit)

    ##################################################################################################################################################
    # test_reboot_marker_allows_existing_reboot_jobsメソッド
    # 起動印があれば、@rebootを残したまま旧cronだけを除く。
    ##################################################################################################################################################
    def test_reboot_marker_allows_existing_reboot_jobs(self):
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
            _, spool, _, service, _ = self.harness(Path(temp), stack)
            (Path(temp) / 'run').mkdir()
            (Path(temp) / 'run/crond.reboot').touch()
            (spool / 'root').write_text('@reboot /keep/job\n* * * * * /old/minecraft_cron1.sh\n')
            baseline.quiesce_cron()
            self.assertEqual('@reboot /keep/job\n', (spool / 'root').read_text())
            self.assertEqual('active', service['active'])

    ##################################################################################################################################################
    # test_old_job_and_package_processes_blockメソッド
    # 実行中の旧shell・更新入口・aptを検出し、無関係な処理は許す。
    ##################################################################################################################################################
    def test_old_job_and_package_processes_block(self):
        with tempfile.TemporaryDirectory() as temp:
            proc = Path(temp)
            (proc / '100').mkdir()
            (proc / '100/status').write_text('PPid:\t0\n')
            (proc / '200').mkdir()
            (proc / '200/comm').write_text('fixture')
            for text in ('bash\0/home/fixture/Linux/platforms/scripts/update.sh', 'bash\0/legacy/minecraft_cron1.sh', 'bash\0/legacy/kubernetes_cron.sh', 'bash\0/home/fixture/Linux/platforms/setup/setup.sh\0update', '/usr/bin/apt-get\0upgrade'):
                (proc / '200/cmdline').write_bytes(text.encode())
                with patch.object(baseline.os, 'getpid', return_value=100), self.assertRaises(ValueError):
                    baseline.active_legacy_jobs(proc)
            (proc / '200/cmdline').write_bytes(b'python3\0/keep/worker.py')
            with patch.object(baseline.os, 'getpid', return_value=100):
                baseline.active_legacy_jobs(proc)
            (proc / '200/comm').write_text('CRON')
            with patch.object(baseline.os, 'getpid', return_value=100), self.assertRaises(ValueError):
                baseline.active_legacy_jobs(proc)

    ##################################################################################################################################################
    # test_common_stops_before_os_changes_and_ansible_retains_cleanupメソッド
    # 物理のOS操作前に検査があり、Ansibleの各入口も旧cron除去を保つ。
    ##################################################################################################################################################
    def test_common_stops_before_os_changes_and_ansible_retains_cleanup(self):
        builder = proxmox.Builder.__new__(proxmox.Builder)
        builder.role = Mock(return_value='physical')
        builder.firewall_ports = Mock(return_value=([], []))
        builder.execute = Mock(side_effect=proxmox.SetupError('busy'))
        with self.assertRaises(proxmox.SetupError):
            builder.common({'name': 'pve-04'})
        builder.execute.assert_called_once()
        self.assertIn('quiesce-cron', builder.execute.call_args.args[2])
        for role in ('common', 'node_config'):
            tasks = yaml.safe_load((ROOT / f'platforms/setup/roles/{role}/tasks/main.yml').read_text(encoding='utf-8'))
            self.assertIn('quiesce-cron', tasks[0]['ansible.builtin.command'])
            self.assertIn("groups['proxmox']", tasks[0]['when'])
        text = (ROOT / 'platforms/setup/roles/node_config/tasks/main.yml').read_text(encoding='utf-8')
        for name in ('update', 'minecraft_cron1', 'kubernetes_cron'):
            self.assertIn(name + '\\.sh', text)

    ##################################################################################################################################################
    # test_crontab_restore_preserves_original_contentメソッド
    # 除去前の実ファイルと権限を元へ戻し、他のジョブも失わない。
    ##################################################################################################################################################
    def test_crontab_restore_preserves_original_content(self):
        with tempfile.TemporaryDirectory() as temp, contextlib.chdir(temp):
            state = Path('state')
            state.mkdir()
            target = Path('crontab')
            original = b'0 1 * * * /home/fixture/Linux/platforms/scripts/update.sh\n0 4 * * * /keep/backup\n'
            target.write_bytes(original)
            before = {'files': baseline.inventory([target])}
            (state / 'files').mkdir()
            (state / 'files/crontab').write_bytes(original)
            target.write_bytes(b'0 4 * * * /keep/backup\n')
            baseline.os.utime(Path.cwd(), (1, 1))
            with patch.object(baseline, 'STATE', state), patch.object(baseline.os, 'chown', create=True):
                baseline.restore_files(before, ['crontab'])
            self.assertEqual(original, target.read_bytes())
            self.assertEqual(before['files'], baseline.inventory([target]))
            self.assertGreater(Path.cwd().stat().st_mtime, 1)


if __name__ == '__main__':
    unittest.main()
