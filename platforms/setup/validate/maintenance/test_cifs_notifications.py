######################################################################################################################################################
# ファイル   : test_cifs_notifications.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Local fake commands and mocked APIs only; no server connection."""
import contextlib
import os
from pathlib import Path
import shlex
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest.mock import patch, Mock
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
import operations
from maintenance import health_operations
from core import operation_lock
from security.ssh_keys import SetupError
from validate.backup.test_backup import settings


######################################################################################################################################################
# CifsAndFailureNotificationTestsクラス
# CIFS不足の更新停止と、運用開始前の失敗通知を確認する。
######################################################################################################################################################
class CifsAndFailureNotificationTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_update_module_failure_keeps_node_cordoned_and_stops_next_hostメソッド
    # 再起動後のCIFS検査失敗でuncordonせず、次のhostを更新しないことを確かめる。
    ##################################################################################################################################################
    def test_update_module_failure_keeps_node_cordoned_and_stops_next_host(self):
        from validate.maintenance import test_update_operations as fixture
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
            state,calls,remote,commands=fixture.UpdateTests().harness(temp,stack,reboot=('ubuntu-201',))
            original=remote.run.side_effect

            ##########################################################################################################################################
            # run 関数
            # CIFS検査だけを失敗させ、他の模擬リモート操作は元のfixtureへ渡す。
            ##########################################################################################################################################
            def run(name,script,**kwargs):
                if script=='/usr/local/sbin/linux-cifs-support check\n':
                    raise SetupError('synthetic-missing-cifs')
                return original(name,script,**kwargs)
            remote.run.side_effect=run
            with self.assertRaises(SetupError): fixture.updates.update(settings(),state,scheduled=True)
            self.assertFalse(any(c.args[0]=='uncordon' for c in commands.call_args_list))
            self.assertEqual(['ubuntu-201'],[name for name,script in calls if 'packages.json' in script])

    ##################################################################################################################################################
    # test_failures_before_start_notify_and_preserve_originalメソッド
    # 開始前の失敗も通知し、通知自体が失敗しても元の例外を保つことを確かめる。
    ##################################################################################################################################################
    def test_failures_before_start_notify_and_preserve_original(self):
        for flag in ('--scheduled','--resume'):
            for point in ('lock','pending','cluster','recovery','load'):
                with self.subTest(flag=flag,point=point), tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
                    state=Path(temp)/'.local/state/linux-setup';state.mkdir(parents=True)
                    error=SetupError('original-'+point)
                    stack.enter_context(patch.object(operations.Path,'home',return_value=Path(temp)))
                    stack.enter_context(patch.object(sys,'argv',['operations.py','backup' if flag=='--scheduled' else 'update',flag]))
                    stack.enter_context(patch.dict(sys.modules,{'fcntl':types.SimpleNamespace()}))
                    stack.enter_context(patch.object(operations,'load_settings',side_effect=[error,settings()] if point=='load' else None,return_value=settings()))
                    stack.enter_context(patch('core.transient_settings.consume'))
                    for name in ('require_controller','configure_diagnostics','recovery_service','cleanup_operation'):
                        stack.enter_context(patch.object(operations,name))
                    stack.enter_context(patch.object(operation_lock,'acquire',side_effect=error if point=='lock' else None))
                    stack.enter_context(patch('backup.degraded.controller_host', return_value='pve-01'))
                    stack.enter_context(patch.object(operations,'recover_backup',side_effect=error if point=='recovery' else None))
                    stack.enter_context(patch.object(operations,'verify_cluster',side_effect=error if point=='cluster' else None))
                    stack.enter_context(patch.object(operations.time,'sleep'))
                    if point=='pending': (state/'settings-pending.json').write_text('{}')
                    notify=stack.enter_context(patch.object(health_operations,'notify',side_effect=RuntimeError('notification-failed')))
                    with self.assertRaises(SetupError) as caught: operations.main()
                    if point!='pending': self.assertIs(error,caught.exception)
                    notify.assert_called_once()
                    self.assertEqual('FAILED',notify.call_args.args[2])

    ##################################################################################################################################################
    # test_single_resultメソッド
    # 再実行の処理名、送達済みの抑止、月次の直送を照合する。
    ##################################################################################################################################################
    def test_single_result(self):
        error = SetupError('failure')
        error.operation_action = 'restore-monthly'
        with patch.dict(sys.modules, fcntl=types.SimpleNamespace()), patch.object(sys, 'argv', ['operations.py', 'health']), patch.object(operations, 'load_settings', return_value={}), patch.object(operations, 'run_operation', side_effect=error), patch.object(health_operations, 'notify') as send:
            with self.assertRaises(SetupError):
                operations.main()
            send.assert_called_once_with({}, 'restore-monthly', 'FAILED')
            error.failure_sent = True
            with self.assertRaises(SetupError):
                operations.main()
            send.assert_called_once()
        with patch('maintenance.recovery_guest.displaced', return_value=False), patch.object(health_operations, 'security_notify') as direct, patch('backup.monthly_restore.run'):
            operations.dispatch(types.SimpleNamespace(action='restore-monthly'), {}, Path('.'))
            direct.assert_not_called()
            for status in ('START', 'END', 'FAILED'):
                health_operations.notify({}, 'restore-monthly', status)
            self.assertEqual(['END', 'FAILED'], [call.args[2] for call in direct.call_args_list])

    ##################################################################################################################################################
    # run_cifsメソッド
    # 一時OS・kernel情報で実shellを動かし、導入・module照合・読込の記録を返す。
    ##################################################################################################################################################
    def run_cifs(self,host='ubuntu-101',failure='',mode='install',mutate=False,missing='',base_ready=True):
        source=((Path(__file__).resolve().parents[4] / 'platforms/setup/tools/cifs_support.sh')).read_text(encoding='utf-8')
        bash=shutil.which('bash') or (r'C:\Program Files\Git\bin\bash.exe' if os.name=='nt' else '/bin/bash')
        with tempfile.TemporaryDirectory(prefix='cifs fixture ') as temp:
            path=Path(temp)
            (path/'os-release').write_text('ID=ubuntu\nVERSION_ID=24.04\n')
            (path/'vmlinuz-6.8.0-next-generic').write_text('fixture')
            posix=path.as_posix()
            if os.name=='nt': posix='/'+posix[0].lower()+posix[2:]
            source=source.replace('/etc/os-release',shlex.quote(posix+'/os-release')).replace('/boot/vmlinuz-',shlex.quote(posix+'/vmlinuz-'))
            if mutate is True: source=source.replace('modprobe cifs','true # missing load')
            if mutate=='unconditional': source=source.replace('ensure_modules "$kernel" "$1"','install_missing install "linux-modules-extra-$kernel"\nensure_modules "$kernel" "$1"')
            fake='''hostname() { echo "$HOST_FIXTURE"; }
uname() { echo 6.8.0-current-generic; }
dpkg-query() {
    local package=${!#}
    if [ "$BASE_READY" = 1 ] || [ -f "$FIXTURE/base-$package" ]; then echo 'install ok installed'; else return 1; fi
}
mount.cifs() { return 0; }
apt-get() {
    echo "apt $*" >> "$TRACE"
    [ "$FAIL_FIXTURE" != apt ] || return 1
    if [ "$FAIL_FIXTURE" = old-package ] && [[ "$*" == *linux-modules-extra-6.8.0-current-generic* ]]; then return 1; fi
    local arg
    for arg in "$@"; do
        case "$arg" in
            cifs-utils|kmod|linux-image-extra-virtual) touch "$FIXTURE/base-$arg" ;;
            linux-modules-extra-*) touch "$FIXTURE/modules-${arg#linux-modules-extra-}" ;;
        esac
    done
}
modinfo() {
    echo "info $*" >> "$TRACE"
    if [ "$FAIL_FIXTURE" = next ] && [[ "$2" == *next* ]]; then return 1; fi
    if { [ "$MISSING" = both ] || [[ "$2" == *"$MISSING"* && -n "$MISSING" ]]; } && [ ! -f "$FIXTURE/modules-$2" ]; then return 1; fi
    return 0
}
modprobe() { echo "load $*" >> "$TRACE"; [ "$FAIL_FIXTURE" != "$1" ]; }
grep() { [ "$FAIL_FIXTURE" != filesystem ]; }
'''
            env=dict(os.environ,HOST_FIXTURE=host,FAIL_FIXTURE=failure,TRACE=posix+'/trace',FIXTURE=posix,MISSING=missing,BASE_READY='1' if base_ready else '0')
            result=subprocess.run([bash,'-s','--',mode],input=(fake+source).encode(),env=env,capture_output=True,timeout=15)
            trace=(path/'trace').read_text() if (path/'trace').exists() else ''
            return result.returncode,trace

    ##################################################################################################################################################
    # test_cifs_three_hosts_install_and_repeat_checkメソッド
    # 対象VM全てで不足分を導入し、確認モードの再実行では導入しないことを確かめる。
    ##################################################################################################################################################
    def test_cifs_three_hosts_install_and_repeat_check(self):
        for host in ('ubuntu-101','ubuntu-201','ubuntu-301'):
            code,trace=self.run_cifs(host,missing='both',base_ready=False)
            self.assertEqual(0,code)
            self.assertIn('linux-image-extra-virtual',trace)
            self.assertIn('linux-modules-extra-6.8.0-current-generic',trace)
            self.assertIn('linux-modules-extra-6.8.0-next-generic',trace)
            self.assertIn('info -k 6.8.0-next-generic cifs',trace)
            self.assertIn('load cifs',trace)
            code,trace=self.run_cifs(host,mode='check')
            self.assertEqual(0,code)
            self.assertNotIn('apt ',trace)

    ##################################################################################################################################################
    # test_usable_modules_do_not_require_apt_or_obsolete_packageメソッド
    # 現在・次回kernelのmoduleがあれば、取得不能な旧パッケージを要求しない。
    ##################################################################################################################################################
    def test_usable_modules_do_not_require_apt_or_obsolete_package(self):
        for mode in ('install','check'):
            for failure in ('apt','old-package'):
                code,trace=self.run_cifs(mode=mode,failure=failure)
                self.assertEqual(0,code)
                self.assertNotIn('apt ',trace)
                for version in ('current','next'):
                    for module in ('cifs','nls_utf8'):
                        self.assertIn('info -k 6.8.0-'+version+'-generic '+module,trace)
                self.assertIn('load cifs',trace)
                self.assertIn('load nls_utf8',trace)

    ##################################################################################################################################################
    # test_only_missing_kernel_is_installed_and_check_never_installsメソッド
    # 不足kernel分だけを補い、確認モードや導入失敗で不足を隠さないことを確かめる。
    ##################################################################################################################################################
    def test_only_missing_kernel_is_installed_and_check_never_installs(self):
        for missing,other in (('current','next'),('next','current')):
            code,trace=self.run_cifs(missing=missing)
            self.assertEqual(0,code)
            self.assertIn('linux-modules-extra-6.8.0-'+missing+'-generic',trace)
            self.assertNotIn('linux-modules-extra-6.8.0-'+other+'-generic',trace)
            code,trace=self.run_cifs(missing=missing,mode='check')
            self.assertNotEqual(0,code)
            self.assertNotIn('apt ',trace)
            self.assertNotEqual(0,self.run_cifs(missing=missing,failure='apt')[0])
        self.assertNotEqual(0,self.run_cifs(base_ready=False,failure='apt')[0])
        code,trace=self.run_cifs(base_ready=False,mode='check')
        self.assertNotEqual(0,code)
        self.assertNotIn('apt ',trace)

    ##################################################################################################################################################
    # test_cifs_wrong_host_and_failed_module_never_passメソッド
    # 対象外host、module不足、読込失敗、filesystem未登録を合格にしない。
    ##################################################################################################################################################
    def test_cifs_wrong_host_and_failed_module_never_pass(self):
        code,trace=self.run_cifs('pve-04');self.assertNotEqual(0,code);self.assertEqual('',trace)
        for failure in ('next','cifs','nls_utf8','filesystem'):
            self.assertNotEqual(0,self.run_cifs(failure=failure)[0])

    ##################################################################################################################################################
    # test_cifs_fault_injection_detects_removed_loadメソッド
    # modprobeを除く改変で読込失敗を見逃す差が現れることを確かめる。
    ##################################################################################################################################################
    def test_cifs_fault_injection_detects_removed_load(self):
        self.assertNotEqual(0,self.run_cifs(failure='cifs')[0])
        self.assertEqual(0,self.run_cifs(failure='cifs',mutate=True)[0])

    ##################################################################################################################################################
    # test_fault_injection_detects_unconditional_obsolete_packageメソッド
    # 不要な旧パッケージを無条件導入する改変を検出できることを確かめる。
    ##################################################################################################################################################
    def test_fault_injection_detects_unconditional_obsolete_package(self):
        self.assertEqual(0,self.run_cifs(failure='old-package')[0])
        self.assertNotEqual(0,self.run_cifs(failure='old-package',mutate='unconditional')[0])

if __name__=='__main__': unittest.main()
