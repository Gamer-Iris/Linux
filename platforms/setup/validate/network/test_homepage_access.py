######################################################################################################################################################
# ファイル   : test_homepage_access.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""実際のAPIへ接続せず、Accessの書込み順序と中断からの再開を確認する。"""
import copy
import json
from pathlib import Path
import sys
import tempfile
import base64
import contextlib
import hashlib
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from network import cloudflare_access as access
from network.homepage_public import settings as public_settings
from security.ssh_keys import SetupError
from validate.crosscutting.test_validate_settings import valid_settings
from network import cloudflare_initial as initial
import apps
from urllib.parse import parse_qs, urlsplit


######################################################################################################################################################
# APIクラス
# 応答喪失と設定の改変を再現する、メモリー内のAPI。
######################################################################################################################################################
class API:
    ##################################################################################################################################################
    # __init__メソッド
    # 所有資源と書込みの順序を初期化する。
    ##################################################################################################################################################
    def __init__(self):
        self.apps, self.idps, self.policies = [], [], []
        self.writes, self.stops, self.last_stop = 0, 0, 0
        self.fail_after = None
        self.corrupt = False

    ##################################################################################################################################################
    # stoppedメソッド
    # 各書込み直前の停止確認を記録する。
    ##################################################################################################################################################
    def stopped(self):
        self.stops += 1

    ##################################################################################################################################################
    # __call__メソッド
    # 必要な公開API形だけを受け取り、それ以外は失敗させる。
    ##################################################################################################################################################
    def __call__(self, settings, path, method='GET', data=None):
        path = path.split('?')[0]
        if method == 'GET':
            if path == '/user/tokens/verify':
                return {'status': 'active', 'id': 'a' * 32}
            if path.endswith('/access/organizations'):
                return {'auth_domain': 'fixture.cloudflareaccess.com'}
            if path.endswith('/access/identity_providers'):
                return copy.deepcopy(self.idps)
            if path.endswith('/access/apps'):
                return copy.deepcopy(self.apps)
            if path.endswith('/policies'):
                rows = copy.deepcopy(self.policies)
                if self.corrupt and rows:
                    rows[0]['decision'] = 'bypass'
                return rows
            if '/access/apps/' in path:
                return copy.deepcopy(next(row for row in self.apps if row['id'] == path.rsplit('/', 1)[-1]))
            if '/cfd_tunnel/' in path or '/zones/' in path:
                return {}
            raise AssertionError('unexpected GET')
        if self.stops <= self.last_stop:
            raise AssertionError('write before stop verification')
        self.last_stop = self.stops
        self.writes += 1
        if path.endswith('/access/identity_providers'):
            row = dict(data, id='idp-fixture')
            self.idps.append(row)
        elif path.endswith('/access/apps'):
            row = dict(data, id='app-fixture', aud='c' * 64)
            self.apps.append(row)
        elif '/policies' in path:
            row = dict(data, id='policy-fixture')
            self.policies[:] = [row]
        elif '/access/apps/' in path:
            row = dict(data, id='app-fixture', aud='c' * 64)
            self.apps[:] = [row]
        else:
            raise AssertionError('unexpected mutation')
        if self.writes == self.fail_after:
            raise SetupError('synthetic lost response')
        return copy.deepcopy(row)


######################################################################################################################################################
# FullAPIクラス
# Accessと14経路を同じ模擬APIで照合し、保護前の書込みを拒否する。
######################################################################################################################################################
class FullAPI(API):
    ##################################################################################################################################################
    # __init__メソッド
    # 同じアカウントのAccess・Tunnel・DNSを保持する。
    ##################################################################################################################################################
    def __init__(self, settings):
        super().__init__()
        self.settings = settings
        self.config, self.records = {}, {}
        self.route_writes = 0
        self.fail_route = None

    ##################################################################################################################################################
    # __call__メソッド
    # 公開名・DNS・Tunnelの状態を実際の呼出し順で保持する。
    ##################################################################################################################################################
    def __call__(self, settings, path, method='GET', data=None):
        cf = self.settings['cloudflare']
        if method == 'GET':
            if path.endswith('/connections'):
                self.stopped()
                return []
            if path.endswith('/configurations'):
                return {'config':copy.deepcopy(self.config)}
            if '/dns_records?' in path:
                name = parse_qs(urlsplit(path).query).get('name', [''])[0]
                return copy.deepcopy(self.records.get(name, []))
            if path.startswith('/zones'):
                zone = {'id':cf['zone_id'], 'name':'gamer-iris.com', 'account':{'id':cf['account_id']}, 'status':'active'}
                if path.startswith('/zones?'):
                    return [zone] if parse_qs(urlsplit(path).query).get('name') == [zone['name']] else []
                return zone
            if '/cfd_tunnel/' in path:
                return {'id':cf['tunnel_id'], 'config_src':'cloudflare'}
        elif '/configurations' in path or '/dns_records' in path:
            protected = access.domains(self.apps[0]) if self.apps else set()
            expected = {cf['hostnames'][key] for key in access.MANAGEMENT}
            assert expected <= protected and len(self.policies) == 1 and self.policies[0]['decision'] == 'allow'
            self.route_writes += 1
            if self.route_writes == self.fail_route:
                raise SetupError('synthetic route interruption')
            if '/configurations' in path:
                self.config = copy.deepcopy(data['config'])
                for rule in self.config['ingress']:
                    if rule.get('hostname') in expected:
                        assert rule['originRequest']['access']['required'] is True
            else:
                self.records[data['name']] = [dict(data, id='d' * 32)]
            return {}
        return super().__call__(settings, path, method, data)


######################################################################################################################################################
# HomepageAccessTestsクラス
# 停止・個別メール・本人確認の欠落を失敗として扱う。
######################################################################################################################################################
class HomepageAccessTests(unittest.TestCase):
    ##################################################################################################################################################
    # setUpメソッド
    # 公開設定に合成の認証項目を合わせる。
    ##################################################################################################################################################
    def setUp(self):
        from validate.core.fixture_io import fixture_write
        self.enterContext(patch.object(access, 'private_write', fixture_write))
        self.settings = public_settings(valid_settings())

    ##################################################################################################################################################
    # test_create_and_idempotent_rerunメソッド
    # 管理10件を1つのAllowとOTPに揃え、別アプリを増やさない。
    ##################################################################################################################################################
    def test_create_and_idempotent_rerun(self):
        api = API()
        with tempfile.TemporaryDirectory() as folder:
            first = access.prepare(self.settings, api, Path(folder), api.stopped)
            second = access.prepare(self.settings, api, Path(folder), api.stopped)
            self.assertEqual(first['app_id'], second['app_id'])
            self.assertEqual(1, len(api.apps))
            self.assertEqual(10, len(access.domains(api.apps[0])))
            self.assertEqual('allow', api.policies[0]['decision'])
            self.assertEqual(['idp-fixture'], api.apps[0]['allowed_idps'])
            self.assertEqual('720h', api.apps[0]['session_duration'])

    ##################################################################################################################################################
    # test_lost_write_response_resumes_owned_resourcesメソッド
    # 作成済み応答を失っても、所有意図から再開して重複させない。
    ##################################################################################################################################################
    def test_lost_write_response_resumes_owned_resources(self):
        for position in (1, 2, 3):
            with self.subTest(position=position), tempfile.TemporaryDirectory() as folder:
                api = API()
                api.fail_after = position
                with self.assertRaises(SetupError):
                    access.prepare(self.settings, api, Path(folder), api.stopped)
                api.fail_after = None
                owner = access.prepare(self.settings, api, Path(folder), api.stopped)
                self.assertEqual(1, len(api.apps))
                self.assertEqual(10, len(owner['protected']))

    ##################################################################################################################################################
    # test_foreign_overlap_is_never_modifiedメソッド
    # 所有の証跡がない既存アプリを変更しない。
    ##################################################################################################################################################
    def test_foreign_overlap_is_never_modified(self):
        api = API()
        api.apps = [{'id': 'foreign', 'name': 'foreign', 'destinations': [{'type': 'public', 'uri': self.settings['cloudflare']['hostnames']['grafana']}]}]
        with tempfile.TemporaryDirectory() as folder, self.assertRaises(SetupError):
            access.prepare(self.settings, api, Path(folder), api.stopped)
        self.assertEqual(0, api.writes)

    ##################################################################################################################################################
    # test_bypass_and_removed_verification_are_detectedメソッド
    # 読戻しでBypassを拒否し、その照合を外した故意の不具合も検出する。
    ##################################################################################################################################################
    def test_bypass_and_removed_verification_are_detected(self):
        ##############################################################################################################################################
        # reject_bypass 関数
        # 同じ拒否試験を正常処理と照合欠落の処理へ適用する。
        ##############################################################################################################################################
        def reject_bypass():
            api = API()
            api.corrupt = True
            with tempfile.TemporaryDirectory() as folder, self.assertRaises(SetupError):
                access.prepare(self.settings, api, Path(folder), api.stopped)
        reject_bypass()
        with patch.object(access, 'verify', return_value='c' * 64):
            with self.assertRaises(AssertionError):
                reject_bypass()

    ##################################################################################################################################################
    # test_removed_stop_check_is_detectedメソッド
    # API書込みを先にする故意の不具合で順序試験が失敗する。
    ##################################################################################################################################################
    def test_removed_stop_check_is_detected(self):
        api = API()
        with tempfile.TemporaryDirectory() as folder, self.assertRaises(AssertionError):
            access.prepare(self.settings, api, Path(folder), lambda: None)

    ##################################################################################################################################################
    # test_full_fourteen_routes_failure_retry_and_renameメソッド
    # 全経路の各書込み失敗から再開し、旧名の保護は経路更新後に外す。
    ##################################################################################################################################################
    def test_full_fourteen_routes_failure_retry_and_rename(self):
        for failed in (None, *range(1, 16)):
            with self.subTest(failed=failed), tempfile.TemporaryDirectory() as folder:
                api = FullAPI(self.settings)
                api.fail_route = failed
                token = base64.b64encode(self.settings['app_secrets']['cloudflare']['token'].encode()).decode()
                with patch.object(initial, 'api', side_effect=api), patch.object(apps, 'publication_closed'), patch.object(apps, 'resource', return_value={'data':{'CLOUDFLARE_TOKEN':token}}), patch.object(access, 'publish_metadata'):
                    if failed:
                        with self.assertRaises(SetupError):
                            initial.prepare(self.settings, state=Path(folder))
                    api.fail_route = None
                    initial.prepare(self.settings, state=Path(folder))
                    before = api.route_writes
                    initial.prepare(self.settings, state=Path(folder))
                    self.assertEqual(before, api.route_writes)
                    self.assertEqual(14, len(api.records))
                    self.assertEqual(15, len(api.config['ingress']))
                    owner = json.loads((Path(folder) / 'cloudflare-access-owner.json').read_text(encoding='utf-8'))
                    self.assertTrue(owner['complete'])

    ##################################################################################################################################################
    # test_finish_keeps_old_protection_until_route_readbackメソッド
    # 名前変更・取り外しの途中失敗では旧名を保護したままにする。
    ##################################################################################################################################################
    def test_finish_keeps_old_protection_until_route_readback(self):
        api = API()
        with tempfile.TemporaryDirectory() as folder:
            owner = access.prepare(self.settings, api, Path(folder), api.stopped)
            old = self.settings['cloudflare']['hostnames']['grafana']
            changed = copy.deepcopy(self.settings)
            changed['cloudflare']['hostnames']['grafana'] = 'changed.example.invalid'
            owner = access.prepare(changed, api, Path(folder), api.stopped)
            self.assertIn(old, access.domains(api.apps[0]))
            changed['cloudflare']['verified_access'] = owner
            target = initial.desired(changed)
            with self.assertRaises(SetupError):
                access.finish(changed, api, folder, owner, target, api.stopped)
            self.assertIn(old, access.domains(api.apps[0]))
            with patch.object(initial, 'canonical', return_value=target), patch.object(access, 'publish_metadata'):
                with self.assertRaises(AssertionError):
                    with self.assertRaises(SetupError):
                        access.finish(changed, api, folder, owner, target, api.stopped)

            ##########################################################################################################################################
            # configured 関数
            # Tunnelの読戻しが新しい経路になった場合を再現する。
            ##########################################################################################################################################
            def configured(settings, path, method='GET', data=None):
                if path.endswith('/configurations'):
                    return {'config':target}
                return api(settings, path, method, data)
            with patch.object(access, 'publish_metadata'):
                access.finish(changed, configured, folder, owner, target, api.stopped)
            self.assertNotIn(old, access.domains(api.apps[0]))

    ##################################################################################################################################################
    # test_metadata_failure_never_marks_initial_setup_completeメソッド
    # 設定画面の照合情報が保存できないと完了記録を作らない。
    ##################################################################################################################################################
    def test_metadata_failure_never_marks_initial_setup_complete(self):
        api = API()
        with tempfile.TemporaryDirectory() as folder:
            owner = access.prepare(self.settings, api, Path(folder), api.stopped)
            settings = copy.deepcopy(self.settings)
            settings['cloudflare']['verified_access'] = owner
            target = initial.desired(settings)

            ##########################################################################################################################################
            # configured 関数
            # Tunnelだけを反映済みとする。
            ##########################################################################################################################################
            def configured(value, path, method='GET', data=None):
                return {'config':target} if path.endswith('/configurations') else api(value, path, method, data)
            with patch.object(access, 'publish_metadata', side_effect=SetupError('synthetic')), self.assertRaises(SetupError):
                access.finish(settings, configured, folder, owner, target, api.stopped)
            self.assertFalse(json.loads((Path(folder) / 'cloudflare-access-owner.json').read_text(encoding='utf-8')).get('complete', False))

    ##################################################################################################################################################
    # test_open_record_and_all_anonymous_pathsメソッド
    # 古い記録・名前変更・保護の欠落を公開前に拒否する。
    ##################################################################################################################################################
    def test_open_record_and_all_anonymous_paths(self):
        api = API()
        with tempfile.TemporaryDirectory() as folder, patch.object(access, 'probe') as probe:
            owner = access.prepare(self.settings, api, Path(folder), api.stopped)
            current = copy.deepcopy(self.settings)
            current['cloudflare']['verified_access'] = owner
            owner.update(complete=True, route_sha256=hashlib.sha256(json.dumps(initial.desired(current), sort_keys=True).encode()).hexdigest())
            file = Path(folder) / 'cloudflare-access-owner.json'
            file.write_text(json.dumps(owner), encoding='utf-8')
            access.before_open(self.settings, folder)
            self.assertEqual(30, probe.call_count)
            for field, value in (('complete', False), ('protected', []), ('route_sha256', 'old')):
                file.write_text(json.dumps(dict(owner, **{field:value})), encoding='utf-8')
                with self.assertRaises(SetupError):
                    access.before_open(self.settings, folder)
            file.write_text(json.dumps(owner), encoding='utf-8')
            probe.side_effect = SetupError('anonymous content visible')
            with self.assertRaises(SetupError):
                access.before_open(self.settings, folder)
            probe.reset_mock()
            probe.side_effect = [access.ProbeUnavailable('offline')] * 29 + [SetupError('exposed')]
            with self.assertRaises(SetupError) as result:
                access.before_open(self.settings, folder)
            self.assertNotIsInstance(result.exception, access.ProbeUnavailable)
            self.assertEqual(30, probe.call_count)

    ##################################################################################################################################################
    # test_normal_and_timed_open_never_scale_before_accessメソッド
    # 通常・時限公開の照合欠落を、起動してしまう故意の不具合で検出する。
    ##################################################################################################################################################
    def test_normal_and_timed_open_never_scale_before_access(self):
        from network import publication

        ##############################################################################################################################################
        # blocked 関数
        # 本人確認以外の事前条件を満たした入口で起動を拒否する。
        ##############################################################################################################################################
        def blocked(minutes):
            with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
                stack.enter_context(patch('orchestrate.require_current'))
                stack.enter_context(patch('orchestrate.generated_changes'))
                for name in ('preflight', 'require_rehearsal', 'require_confirmation', 'close'):
                    stack.enter_context(patch.object(publication, name))
                stack.enter_context(patch.object(apps, 'publication_closed'))
                stack.enter_context(patch('network.timed_publication.arm'))
                stack.enter_context(patch('builtins.input', return_value='OPEN'))
                stack.enter_context(patch.object(publication.sys.stdin, 'isatty', return_value=True))
                scale = stack.enter_context(patch.object(publication, 'set_replicas', side_effect=AssertionError('unsafe start')))
                with self.assertRaises(SetupError):
                    publication.publish(self.settings, Path(folder), minutes)
                scale.assert_not_called()
        for minutes in (None, 5):
            blocked(minutes)
            with patch.object(access, 'before_open'):
                with self.assertRaises(AssertionError):
                    blocked(minutes)

    ##################################################################################################################################################
    # test_restore_and_backup_never_resume_unprotected_connectorメソッド
    # 復元とバックアップ復帰で保護不明なら公開を閉じ、自動同期も戻さない。
    ##################################################################################################################################################
    def test_restore_and_backup_never_resume_unprotected_connector(self):
        from core import operations_runtime as runtime
        for purpose in ('restore', 'backup'):
            with self.subTest(purpose=purpose), tempfile.TemporaryDirectory() as folder:
                state = Path(folder)
                job = runtime.Quiesce(self.settings, state, '20270103T000000Z-12345678', purpose)
                session = 'a' * 32
                self.enterContext(patch.object(job, 'tunnel_session', return_value=session))
                job.saved = {
                    'session': session,
                    'workloads': [
                        {'kind':'deployment', 'name':'homepage', 'namespace':'homepage', 'uid':'1', 'replicas':1},
                        {'kind':'deployment', 'name':'cloudflare', 'namespace':'cloudflare', 'uid':'2', 'replicas':1}
                    ],
                    'applications':{'cloudflare':{'uid':'3', 'automated':{'prune':True}}}, 'crons':[]
                }
                with patch.object(job, 'check_uid'), patch.object(access, 'before_open', side_effect=SetupError('denied')) as guard, patch.object(runtime, 'kubectl', return_value=SimpleNamespace(stdout=b'')) as command, patch.object(runtime, 'patch_resource') as patcher:
                    with self.assertRaises(SetupError):
                        job.resume()
                    self.assertTrue(any('deployment/homepage' in call.args for call in command.call_args_list))
                    self.assertFalse(any('deployment/cloudflare' in call.args for call in command.call_args_list))
                    patcher.assert_not_called()
                    self.assertFalse((state / 'resumed').exists())
                    guard.side_effect = None
                    with self.assertRaises(AssertionError):
                        with self.assertRaises(SetupError):
                            job.resume()

    ##################################################################################################################################################
    # test_lookup_failureメソッド
    # APIと記録の一時障害を保護の欠落と区別する。
    ##################################################################################################################################################
    def test_lookup_failure(self):
        for api_error in (True, False):
            with tempfile.TemporaryDirectory() as temp, patch.object(apps, 'resource', return_value={'spec': {'replicas': 1}}) as query, patch.object(access.time, 'sleep') as pause, patch('network.publication.close') as close, patch('maintenance.health_operations.security_notify') as notify:
                if api_error:
                    query.side_effect = SetupError('api')
                with patch('network.homepage_public.settings', return_value=self.settings), patch.object(Path, 'read_text', side_effect=OSError('read')):
                    with self.assertRaises(access.ProbeUnavailable):
                        access.monitor(self.settings, Path(temp))
                self.assertEqual(3, query.call_count)
                self.assertEqual([10, 10], [c.args[0] for c in pause.call_args_list])
                notify.assert_called_once()
                close.assert_not_called()

    ##################################################################################################################################################
    # test_daily_failure_closes_even_if_notification_failsメソッド
    # API tokenを使わない点検で、照合と通知の失敗を閉鎖に結び付ける。
    ##################################################################################################################################################
    def test_daily_failure_closes_even_if_notification_fails(self):
        self.enterContext(patch('network.publication.request_stop'))
        self.enterContext(patch('network.publication.tunnel_owner'))
        with patch.object(apps, 'resource', return_value={'spec':{'replicas':1}}), patch.object(access, 'before_open', side_effect=SetupError('denied')), patch('network.publication.close') as close, patch('maintenance.health_operations.security_notify', side_effect=OSError('offline')):
            with self.assertRaises(OSError):
                access.monitor(self.settings, Path('.'))
            close.assert_called_once()

    ##################################################################################################################################################
    # test_transient_failure_retries_without_closingメソッド
    # 通信障害を3回確認し、通知失敗でも公開の保護を取り外さない。
    ##################################################################################################################################################
    def test_transient_failure_retries_without_closing(self):
        for notification in (None, OSError('offline')):
            with patch.object(apps, 'resource', return_value={'spec':{'replicas':1}}), patch.object(access, 'before_open', side_effect=access.ProbeUnavailable('offline')) as probe, patch.object(access.time, 'sleep') as pause, patch('network.publication.close') as close, patch('maintenance.health_operations.security_notify', side_effect=notification):
                with self.assertRaises(access.ProbeUnavailable):
                    access.monitor(self.settings, Path('.'))
                self.assertEqual(3, probe.call_count)
                self.assertEqual(2, pause.call_count)
                close.assert_not_called()

    ##################################################################################################################################################
    # test_probe_never_reads_body_and_distinguishes_unavailableメソッド
    # 5xx・通信断と200・不正な転送先を分け、内容を読み取らない。
    ##################################################################################################################################################
    def test_probe_never_reads_body_and_distinguishes_unavailable(self):
        from unittest.mock import MagicMock
        import urllib.error
        for code, cloudflare_error in ((200, False), (302, False), (503, False), (503, True)):
            response = MagicMock()
            response.status = code
            response.headers = {'Location': 'https://wrong.example/cdn-cgi/access/login'}
            if cloudflare_error:
                response.headers.update({'cf-error-type':'52x', 'cf-error-origin':'edge'})
            response.__enter__.return_value = response
            with patch.object(access.urllib.request, 'build_opener') as opener:
                opener.return_value.open.return_value = response
                expected = access.ProbeUnavailable if cloudflare_error else SetupError
                with self.assertRaises(expected) as caught:
                    access.probe('origin.example', 'team.example')
                if not cloudflare_error:
                    self.assertNotIsInstance(caught.exception, access.ProbeUnavailable)
                response.read.assert_not_called()
        with patch.object(access.urllib.request, 'build_opener') as opener:
            opener.return_value.open.side_effect = urllib.error.URLError('unavailable')
            with self.assertRaises(access.ProbeUnavailable):
                access.probe('origin.example', 'team.example')

    ##################################################################################################################################################
    # test_resume_stopメソッド
    # 停止要求が復帰の前後に入っても保存した公開を戻さない。
    ##################################################################################################################################################
    def test_resume_stop(self):
        self.enterContext(patch.dict(sys.modules, fcntl=unittest.mock.Mock(LOCK_EX=2, LOCK_NB=4)))
        from core import operations_runtime as runtime
        from network import publication
        for purpose in ('restore', 'backup', 'upgrade', 'resources', 'manual-minecraft', 'credentials'):
            for stop in ('before', 'busy', 'changed', 'pending', 'scale', 'sync', 'pipe', 'none'):
                with self.subTest(purpose=purpose, stop=stop), tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
                    home = Path(folder)
                    state = home / '.local/state/linux-setup'
                    state.mkdir(parents=True)
                    stack.enter_context(patch.object(Path, 'home', return_value=home))
                    session = 'a' * 32
                    stack.enter_context(patch('security.node_guard_control.current_session', side_effect=lambda *args: (state / 'published').read_text()))
                    marker = state / 'published'
                    marker.write_text(session)
                    self.settings['github'] = dict(owner='fixture')
                    work = state / 'operations' / '20270103T000000Z-12345678'
                    job = runtime.Quiesce(self.settings, work, work.name, purpose, ('cloudflare', 'homepage'))

                    ##################################################################################################################################
                    # resource 関数
                    # 公開中の台数と同期設定を返す。
                    ##################################################################################################################################
                    def resource(kind, name=None, namespace=None):
                        if kind == 'application':
                            source = dict(repoURL='https://github.com/fixture/Linux.git', path='apps')
                            spec = dict(source=source, destination=dict(namespace=name), syncPolicy=dict(automated=dict(selfHeal=True)))
                            return dict(metadata=dict(uid=name), spec=spec)
                        if kind == 'deployments':
                            spec = dict(selector=dict(matchLabels=dict(app=namespace)), replicas=1)
                            return dict(items=[dict(metadata=dict(name=namespace, uid=namespace), spec=spec)])
                        if kind in ('jobs', 'cronjobs', 'statefulsets'):
                            return dict(items=[])
                        return dict(metadata=dict(uid=name))

                    with patch.object(runtime, 'resource', side_effect=resource), patch.object(runtime, 'kubectl', return_value=SimpleNamespace(stdout=b'')), patch.object(runtime, 'patch_resource'):
                        job.acquire()
                    self.assertEqual(job.saved['session'], session)
                    job = runtime.Quiesce(self.settings, work, work.name, purpose)
                    if stop in ('before', 'busy'):
                        publication.request_stop(state)
                        if stop == 'before':
                            (state / 'game-stopping').unlink()
                    if stop == 'pending':
                        (state / 'cloudflare-close.json').touch()
                    if stop == 'changed':
                        marker.write_text('b' * 32)
                    stack.enter_context(patch.object(job, 'check_uid'))
                    stack.enter_context(patch.object(access, 'before_open'))
                    notice = stack.enter_context(patch.object(publication, 'notify_failure'))
                    events = []
                    scales = []

                    ##################################################################################################################################
                    # command 関数
                    # 記録した台数を戻す瞬間の停止を模擬する。
                    ##################################################################################################################################
                    def command(*args):
                        if 'scale' in args:
                            if stop == 'pipe' and args[1] == 'cloudflare' and args[-1] == '--replicas=1':
                                publication.request_stop(state)
                                scales.append(('cloudflare', '--replicas=0'))
                            scales.append((args[1], args[-1]))
                            if args[1] == 'cloudflare' and stop == 'scale':
                                marker.unlink(missing_ok=True)
                        return SimpleNamespace(stdout=b'')

                    ##################################################################################################################################
                    # apply 関数
                    # 自動同期を戻す瞬間の停止を模擬する。
                    ##################################################################################################################################
                    def apply(*args):
                        if args[1] == 'homepage':
                            self.assertTrue(args[-1]['spec']['syncPolicy']['automated'])
                            return
                        events.append(args[-1]['spec']['syncPolicy']['automated'])
                        if stop == 'sync':
                            marker.unlink(missing_ok=True)

                    stack.enter_context(patch.object(runtime, 'kubectl', side_effect=command))
                    stack.enter_context(patch.object(runtime, 'patch_resource', side_effect=apply))
                    with patch('builtins.print', side_effect=BrokenPipeError() if stop == 'pipe' else None) as result:
                        if stop == 'pipe':
                            observed = []
                            notice.side_effect = lambda *args: observed.append((result.called, scales[-1]))
                        job.resume()
                    if stop == 'pipe':
                        self.assertEqual(observed, [(False, ('cloudflare', '--replicas=0'))])
                        self.assertTrue((state / 'game-stopping').exists())
                    if stop == 'pending':
                        self.assertIn('unpublish', result.call_args.args[0])
                    elif stop != 'none':
                        self.assertIn('Tunnel', result.call_args.args[0])
                    self.assertIn(('homepage', '--replicas=1'), scales)
                    self.assertEqual([value for name, value in scales if name == 'cloudflare'][-1], '--replicas=' + str(int(stop == 'none')))
                    self.assertEqual(bool(events and events[-1]), stop == 'none')
                    if stop in ('before', 'busy', 'changed', 'pending'):
                        self.assertNotIn(('cloudflare', '--replicas=1'), scales)
                        self.assertFalse(any(events))
                    self.assertEqual(notice.called, stop in ('scale', 'sync', 'pipe'))
                    self.assertTrue((work / 'resumed').exists())

    ##################################################################################################################################################
    # test_health_emergencyメソッド
    # Access異常で閉鎖と通知に失敗した時は両方を遮断し未達を残す。
    ##################################################################################################################################################
    def test_health_emergency(self):
        self.enterContext(patch.dict(sys.modules, fcntl=unittest.mock.Mock(LOCK_EX=2, LOCK_NB=4)))
        from network import publication
        with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
            state = Path(folder) / '.local/state/linux-setup'
            state.mkdir(parents=True)
            (state / 'published').touch()
            (state / 'cluster-uid').write_text('id')
            stack.enter_context(patch.object(Path, 'home', return_value=Path(folder)))
            stack.enter_context(patch.object(apps, 'resource', return_value=dict(spec=dict(replicas=1))))
            stack.enter_context(patch.object(publication, 'resource', return_value=dict(metadata=dict(uid='id'))))
            stack.enter_context(patch.object(publication, 'kubectl'))
            stack.enter_context(patch.object(access, 'before_open', side_effect=SetupError('denied')))
            stack.enter_context(patch.object(publication, 'close', side_effect=SetupError('failed')))
            stack.enter_context(patch('core.operations_runtime.Remote'))
            game = stack.enter_context(patch.object(publication, 'game_access'))
            tunnel = stack.enter_context(patch.object(publication, 'close_tunnel', side_effect=TimeoutError()))
            stack.enter_context(patch('maintenance.health_operations.security_notify', side_effect=OSError()))
            with self.assertRaises((SetupError, OSError)):
                access.monitor(self.settings, state)
            game.assert_called_once_with(self.settings, 'close')
            tunnel.assert_called_once()
            self.assertTrue(json.loads((state / 'confirmation-emergency.json').read_bytes())['pending'])
            self.assertFalse((state / 'published').exists())

    ##################################################################################################################################################
    # test_publication_identityメソッド
    # 公開の印と同じ世代だけを保存し、停止中や時限の失効後は許可しない。
    ##################################################################################################################################################
    def test_publication_identity(self):
        from core import operations_runtime as runtime
        import datetime
        with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
            state = Path(folder) / '.local/state/linux-setup'
            state.mkdir(parents=True)
            stack.enter_context(patch.object(Path, 'home', return_value=Path(folder)))
            clock = stack.enter_context(patch.object(runtime, 'time'))
            clock.time.return_value = 100
            job = runtime.Quiesce(self.settings, state, '20270103T000000Z-12345678', 'resources')
            marker = state / 'published'
            session = 'a' * 32
            marker.write_text(session)
            (state / 'cluster-uid').write_text('cluster')
            game = '192.0.2.9'
            self.settings['network']['service_ips']['minecraft_proxy'] = game
            (state / 'production-published.json').write_text(json.dumps(dict(game=game, session=session)))
            info = Path.stat
            stack.enter_context(patch.object(Path, 'stat', lambda path, **kw: SimpleNamespace(st_mode=info(path).st_mode & ~0o077) if not kw and path.parent == state else info(path, **kw)))
            self.assertEqual(job.tunnel_session(), session)
            marker.write_text('b' * 32)
            self.assertIsNone(job.tunnel_session())
            marker.write_text(datetime.datetime.fromtimestamp(90, datetime.timezone.utc).isoformat())
            timer = state / 'publication-test.json'
            timer.write_text(json.dumps(dict(cluster_uid='cluster', deadline=120, run=session)))
            self.assertEqual(job.tunnel_session(), 'timed-' + session)
            clock.time.return_value = 120
            self.assertIsNone(job.tunnel_session())


if __name__ == '__main__':
    unittest.main()
