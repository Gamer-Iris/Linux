######################################################################################################################################################
# ファイル   : test_update_entry.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

from pathlib import Path, PurePosixPath
import re
import shlex
import unittest
from unittest.mock import Mock, patch

import yaml
import operations
from validate.crosscutting.test_shell_behavior import run
from validate.bootstrap.test_proxmox import settings as host_settings

ROOT = Path(__file__).resolve().parents[4]


######################################################################################################################################################
# UpdateEntryTestsクラス
# 引数による入口の選択と、実際に生成するtimerと手順書の一致を守る。
######################################################################################################################################################
class UpdateEntryTests(unittest.TestCase):
    ##################################################################################################################################################
    # dispatchメソッド
    # 前提確認と実行だけを代替し、引数の分岐を本物のshellで通す。
    ##################################################################################################################################################
    def dispatch(self, arguments):
        script = '''source platforms/setup/setup.sh
LOG_DIR=/dev/null
mkdir() { :; }
log() { :; }
log_error() { echo "$*" >&2; }
exec() { printf 'DISPATCH'; printf ' <%s>' "$@"; printf '\\n'; exit 0; }
for f in check_prerequisites check_not_root check_settings check_git_checkout check_roles check_inventory check_ssh check_appnotice check_github_api_permissions check_argocd_key check_rook_env check_secrets_k8s_prerequisites confirm_execution check_collections capture_runtime_images capture_build_evidence publish_greetmate_release; do eval "$f() { :; }"; done
run_ansible() { printf 'ANSIBLE MODE=%s\\n' "$MODE"; }
'''
        return run(script + 'main ' + shlex.join(arguments))

    ##################################################################################################################################################
    # test_update_first_reaches_operations_and_options_first_stopメソッド
    # 通常・定期・再開は運用入口へ渡し、オプション先行を誤ってAnsibleへ渡さない。
    ##################################################################################################################################################
    def test_update_first_reaches_operations_and_options_first_stop(self):
        for suffix in ([], ['--scheduled'], ['--resume']):
            result = self.dispatch(['update', *suffix])
            self.assertEqual(0, result.returncode, result.stderr)
            self.assertIn('/operations.py> <update>', result.stdout)
            self.assertNotIn('ANSIBLE', result.stdout)
            for argument in suffix:
                self.assertIn('<' + argument + '>', result.stdout)
        for prefix in (['--yes'], ['--dry-run'], ['--limit', 'workers']):
            for suffix in ([], ['--scheduled']):
                result = self.dispatch([*prefix, 'update', *suffix])
                self.assertEqual(2, result.returncode, result.stderr)
                self.assertIn('setup.sh update', result.stderr)
                self.assertNotIn('ANSIBLE', result.stdout)
                self.assertNotIn('DISPATCH', result.stdout)

    ##################################################################################################################################################
    # test_remaining_modes_reach_existing_rolesメソッド
    # 各MODEの入口・タグ・roleの実体があり、更新用roleだけは残らない。
    ##################################################################################################################################################
    def test_remaining_modes_reach_existing_roles(self):
        plays = yaml.safe_load((ROOT / 'platforms/setup/site.yml').read_text(encoding='utf-8'))
        roles = {role['role'] for play in plays for role in play['roles']}
        self.assertNotIn('update', roles)
        self.assertFalse((ROOT / 'platforms/setup/roles/update').exists())
        for mode in ('common', 'control-plane', 'secrets', 'workers', 'node-config'):
            for prefix in ([], ['--yes']):
                result = self.dispatch([*prefix, mode])
                self.assertEqual(0, result.returncode, result.stderr)
                self.assertIn('ANSIBLE MODE=' + mode, result.stdout)
            selected = [p for p in plays if mode in p['tags']]
            self.assertTrue(selected, mode)
            for play in selected:
                for role in play['roles']:
                    self.assertTrue((ROOT / 'platforms/setup/roles' / role['role'] / 'tasks/main.yml').is_file())
                    if 'vars' in role and 'cp_phase' in role['vars']:
                        self.assertTrue((ROOT / 'platforms/setup/roles/control_plane/tasks' / (role['vars']['cp_phase'] + '.yml')).is_file())

    ##################################################################################################################################################
    # test_timer_documentation_matches_generated_unitsメソッド
    # 手順書の全7行を、生成した起動引数・時刻・条件と照合する。
    ##################################################################################################################################################
    def test_timer_documentation_matches_generated_units(self):
        with patch.object(operations, 'privileged') as install, patch('security.ssh_login.install'), patch('maintenance.control_watch_setup.install') as watch, patch('maintenance.recurring.observe') as observed:
            operations.timers({}, PurePosixPath('/fixture/state'))
        watch.assert_called_once_with({})
        self.assertEqual('watch', observed.call_args.args[2])
        self.assertEqual({}, observed.call_args.kwargs['anchors'])
        units = {Path(call.args[1][-1]).name: call.kwargs['data'].decode() for call in install.call_args_list if call.args[1][0] == 'install'}
        text = (ROOT / 'docs/operations.md').read_text(encoding='utf-8')
        rows = [line.split('|')[1:-1] for line in text.splitlines() if line.startswith('|') and '.timer`' in line]
        self.assertEqual(7, len(rows))
        documented = set()
        for row in rows:
            _, readable, timer, arguments, calendar, host, _ = [cell.strip().strip('`') for cell in row]
            self.assertEqual('ubuntu-101', host)
            self.assertEqual(1, sum(timer == cell.strip().strip('`') for cells in rows for cell in cells))
            documented.add(timer)
            entries = [calendar]
            if '、' in calendar:
                prefix, times, zone = calendar.rsplit(' ', 2)
                entries = [f'{prefix} {entry} {zone}' for entry in times.split('、')]
            self.assertEqual(entries, re.findall(r'^OnCalendar=(.*)$', units[timer], re.MULTILINE))
            self.assertIn('Persistent=true\n', units[timer])
            if timer == 'linux-confirmation.timer':
                from maintenance.schedules import LIMIT
                self.assertIn(f'TimeoutStartSec={LIMIT}min\n', units['linux-confirmation.service'])
                self.assertIn('AccuracySec=1s\n', units[timer])
            service = units[timer.replace('.timer', '.service')]
            self.assertIn('setup.sh" ' + arguments + '\n', service)
            self.assertIn('ConditionPathExists=/fixture/state/operations-ready\n', service)
            self.assertIn('recover-backup --resume', service)
            for entry in entries:
                hours, minute = re.search(r' (\d{2}(?:,\d{2})*):(\d{2}):00 ', entry).groups()
                for hour in hours.split(','):
                    self.assertIn(hour + ':' + minute, readable)
                for machine, japanese in [('Mon..Sat', '月〜土'), ('Sun', '日曜'), ('Tue', '火曜'), ('Thu', '木曜'), ('*-*-01', '毎月1日')]:
                    if entry.startswith(machine):
                        self.assertIn(japanese, readable)
        self.assertEqual({name for name in units if name.endswith('.timer')}, documented)

    ##################################################################################################################################################
    # test_current_notification_distribution_scopes_and_protects_settingsメソッド
    # 現在の配布処理で管理VM以外へ全設定を渡さず、所有者限定で保存する。
    ##################################################################################################################################################
    def test_current_notification_distribution_scopes_and_protects_settings(self):
        from security import credentials
        from security.ssh_keys import load_hosts
        from core.settings_scope import for_host
        settings = host_settings()
        settings['appnotice'] = {'enabled': True, 'ip': '192.0.2.6', 'username': 'pve-06'}
        settings['discord'] = {'url': 'fixture-notice'}
        hosts = {node['name']: node for node in load_hosts(settings, ['proxmox', 'control_plane', 'workers'])}
        remote = Mock(hosts=hosts)
        remote.base.side_effect = lambda name: ['fixture', name]
        with patch.object(credentials, 'Remote', return_value=remote), patch.object(credentials, 'command') as command:
            credentials.distribute(settings, b'controller-fixture')
        self.assertEqual(9, command.call_count)
        for call in command.call_args_list:
            name = call.args[0][1]
            text = call.args[0][-1]
            self.assertIn('umask 077', text)
            self.assertIn('os.chmod(p,0o600)', text)
            self.assertIn('os.replace(candidate,p)', text)
            payload = call.kwargs['data']
            if name == 'ubuntu-101':
                self.assertEqual(b'controller-fixture', payload)
            else:
                self.assertEqual(for_host(settings, name), yaml.safe_load(payload))


if __name__ == '__main__':
    unittest.main()
