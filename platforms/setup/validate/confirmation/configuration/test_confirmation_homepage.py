######################################################################################################################################################
# ファイル   : test_confirmation_homepage.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Homepageの配備照合で不足や失敗を合格にしないことを確認する。"""
import json
import copy
import tempfile
import time
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import patch, MagicMock
import yaml
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from confirmation.configuration import confirmation_homepage as subject


######################################################################################################################################################
# HomepageTestsクラス
# 登録資材を使ってHomepageの表示と保護を検査する。
######################################################################################################################################################
class HomepageTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_registered_policy_denies_management_vmメソッド
    # 登録したPod限定の許可からVMの無応答を再現する。
    ##################################################################################################################################################
    def test_registered_policy_denies_management_vm(self):
        import urllib.request
        from urllib.parse import urlsplit
        policies = list(yaml.safe_load_all(((Path(__file__).resolve().parents[5] / 'platforms/kubernetes/apps/homepage/homepage-netpol.yml')).read_text(encoding='utf8')))
        policy = next(row for row in policies if row['metadata']['name'] == 'allow-information')
        public = next(row for row in policies if row['metadata']['name'] == 'allow-homepage')
        self.assertTrue(all('namespaceSelector' in peer for rule in policy['spec']['ingress'] for peer in rule['from']))

        ##############################################################################################################################################
        # respond 関数
        # LANの許可された入口だけを肯定応答にする。
        ##############################################################################################################################################
        def respond(request, **kwargs):
            url = request if isinstance(request, str) else request.full_url
            port = urlsplit(url).port or 80
            target_port = 8081 if port == 80 else port
            rules = public['spec']['ingress'] if port in (80, 8082) else policy['spec']['ingress']
            # 管理VMはPodの名前空間を持たない。LANのipBlockで許可した口だけへ届く。
            allowed = any(any(entry['port'] == target_port for entry in rule.get('ports', [])) and any('ipBlock' in peer for peer in rule['from']) for rule in rules)
            if not allowed: raise TimeoutError()
            if '/api/' in url:
                import urllib.error
                raise urllib.error.HTTPError(url, 404, 'fixture', {}, None)
            response = MagicMock()
            response.__enter__.return_value.status = 200
            return response
        with patch.object(subject, 'kubectl', return_value=SimpleNamespace(stdout=json.dumps({'spec': {'clusterIP': '192.0.2.1'}}))), patch.object(urllib.request, 'build_opener') as opener:
            opener.return_value.open.side_effect = respond
            self.assertEqual({'W01-13': True}, subject.direct_denied({'network': {'service_ips': {'homepage': '192.0.2.2'}}}))

    ##################################################################################################################################################
    # test_live_read_comparisonメソッド
    # 稼働中の読取り結果が期待値と異なる場合を検出する。
    ##################################################################################################################################################
    def test_live_read_comparison(self):
        root = Path(__file__).resolve().parents[5]
        maps = {}
        resources = []
        for path in (root / 'platforms/kubernetes/apps/homepage').glob('*.yml'):
            for row in yaml.safe_load_all(path.read_text(encoding='utf8')):
                if row and row.get('kind') == 'ConfigMap':
                    maps[row['metadata']['name']] = row
                if row and row.get('kind') in ('Deployment', 'Service', 'PersistentVolumeClaim'):
                    value = copy.deepcopy(row)
                    value['metadata']['generation'] = 1
                    value['status'] = {'phase': 'Bound', 'observedGeneration': 1, 'availableReplicas': 1}
                    resources.append(value)
                    if row['kind'] == 'Deployment':
                        resources.append({'kind': 'Pod', 'metadata': {'labels': row['spec']['selector']['matchLabels']}, 'spec': copy.deepcopy(row['spec']['template']['spec']), 'status': {'phase': 'Running', 'conditions': [{'type': 'Ready', 'status': 'True'}]}})
        for mode in ('normal', 'revision', 'missing', 'service', 'different', 'unreadable', 'interrupted'):
            calls = []

            ##########################################################################################################################################
            # read 関数
            # 照合に使う読取り結果を模擬する。
            ##########################################################################################################################################
            def read(*args):
                calls.append(args)
                self.assertEqual('get', args[2])
                if mode == 'unreadable' or mode == 'interrupted' and len(calls) == 3:
                    raise OSError('fixture')
                if args[3] == 'pods,services,persistentvolumeclaims,deployments':
                    value = {'items': [] if mode == 'missing' else [row for row in resources if mode != 'service' or row['metadata'].get('name') != 'homepage-service']}
                elif args[3] == 'application':
                    value = {'status': {'sync': {'status': 'Synced', 'revision': 'b'*40 if mode == 'revision' else 'a'*40}, 'health': {'status': 'Healthy'}}}
                else:
                    value = dict(maps[args[4]])
                    if mode == 'different':
                        value['data'] = {'unexpected': 'fixture'}
                return SimpleNamespace(stdout=json.dumps(value).encode())
            with self.subTest(mode=mode), patch.object(subject, 'kubectl', side_effect=read), patch('confirmation.run.confirmation_automatic.revision', return_value='a'*40):
                if mode in ('unreadable', 'interrupted'):
                    with self.assertRaises(OSError):
                        subject.deployed()
                else:
                    self.assertEqual({'W01-09': mode == 'normal'}, subject.deployed())
            self.assertTrue(calls)

    ##################################################################################################################################################
    # test_information_freshness_and_differenceメソッド
    # 新しい取得値だけを表示照合に渡し、差分と読取り失敗を成功にしない。
    ##################################################################################################################################################
    def test_information_freshness_and_difference(self):
        from confirmation.external import confirmation_screen_worker as worker
        for mode in ('normal', 'old', 'stale', 'different', 'unreadable'):
            page = MagicMock()
            page.request.get.return_value.status = 200
            page.request.get.return_value.json.return_value = {'stale': mode == 'stale', 'at': time.time() * 1000 - (2200000 if mode == 'old' else 100), 'value': {'fixture': True}}
            page.evaluate.return_value = mode != 'different'
            if mode == 'unreadable':
                page.request.get.side_effect = OSError()
            with self.subTest(mode=mode):
                if mode == 'unreadable':
                    with self.assertRaises(OSError):
                        worker.homepage_information(page, {'url': 'http://fixture.invalid'})
                else:
                    self.assertEqual(mode == 'normal', worker.homepage_information(page, {'url': 'http://fixture.invalid'}))
            if mode in ('old', 'stale'):
                page.evaluate.assert_not_called()

    ##################################################################################################################################################
    # test_browser_cleanup_on_failureメソッド
    # 状態照合が途中で失敗してもブラウザーと文脈を必ず閉じる。
    ##################################################################################################################################################
    def test_browser_cleanup_on_failure(self):
        from confirmation.external import confirmation_screen_worker as worker
        runtime = MagicMock()
        module = SimpleNamespace(sync_playwright=lambda: runtime)
        browser = runtime.__enter__.return_value.chromium.launch.return_value
        for failed in (False, True):
            with patch.dict(sys.modules, {'playwright.sync_api': module}), patch.object(worker, 'homepage_status', side_effect=OSError() if failed else None, return_value=True):
                if failed:
                    with self.assertRaises(OSError):
                        worker.run({'status_only': True})
                else:
                    result = worker.run({'status_only': True})
                    self.assertTrue(result['checks']['W01-11'])
                    self.assertEqual('ok', result['status'])
            browser.close.assert_called()
            browser.new_context.return_value.close.assert_called()

    ##################################################################################################################################################
    # test_transition_rejects_old_cycleメソッド
    # 停止と復帰の実行番号・版・色が一致する場合だけを合格にする。
    ##################################################################################################################################################
    def test_transition_rejects_old_cycle(self):
        from confirmation.recovery import confirmation_operations as operations
        for mode in ('normal', 'run', 'revision', 'color', 'unreadable'):
            saved = {'run': 'one' if mode != 'run' else 'old', 'commit': 'a'*40 if mode != 'revision' else 'b'*40, 'at': 99, 'valid': True}
            with self.subTest(mode=mode), patch.object(operations, 'private_json', side_effect=OSError() if mode == 'unreadable' else [saved, {'run': 'one'}]), patch('confirmation.run.confirmation_automatic.revision', return_value='a'*40), patch.object(subject, 'status_view', return_value=mode != 'color'):
                if mode == 'unreadable':
                    with self.assertRaises(OSError):
                        subject.transition({}, Path('.'), 'minecraft-start', 100, {})
                else:
                    self.assertEqual({'W01-11': mode == 'normal'}, subject.transition({}, Path('.'), 'minecraft-start', 100, {}))

    ##################################################################################################################################################
    # test_restore_content_and_cleanupメソッド
    # 専用PVCの全内容と保存ファイルを読み、起動途中の失敗も所有Podだけを回収する。
    ##################################################################################################################################################
    def test_restore_content_and_cleanup(self):
        import apps
        from backup import backup_volumes as volumes
        from confirmation.recovery import confirmation_operations as operations
        item = {'namespace': 'homepage', 'name': 'homepage-settings', 'key': 'volume-homepage', 'content_sha256': 'a'*64}
        for mode in ('normal', 'different', 'absent', 'unreadable', 'interrupted', 'cleanup'):
            with tempfile.TemporaryDirectory() as folder:
                settings = Path(folder) / 'fixture.yml'
                settings.write_text('synthetic')
                with self.subTest(mode=mode), patch.object(apps, 'SETTINGS', settings), patch.object(operations, 'restore_record'), patch.object(operations, 'private_json', side_effect=[{'run': 'test-run'}, {'volumes': [item]}]), patch.object(apps, 'resource', return_value={'metadata': {'annotations': {'linux-setup-run': 'test-run', 'linux-source-key': item['key']}}}), patch.object(subject, 'kubectl', side_effect=[SimpleNamespace(stdout=b''), SimpleNamespace(stdout=b'absent\nabsent\n' if mode == 'absent' else b'present\npresent\n')]), patch.object(volumes, 'pod', side_effect=OSError() if mode == 'interrupted' else None) as pod, patch.object(volumes, 'content_digest', side_effect=OSError() if mode == 'unreadable' else None, return_value='b'*64 if mode == 'different' else 'a'*64), patch.object(volumes, 'release', side_effect=OSError() if mode == 'cleanup' else None) as release:
                    if mode in ('unreadable', 'interrupted', 'cleanup'):
                        with self.assertRaises(OSError):
                            subject.restored(Path(folder))
                    else:
                        self.assertEqual({'W01-14': mode in ('normal', 'absent')}, subject.restored(Path(folder)))
                        if mode in ('normal', 'absent'):
                            supplement = json.loads((Path(folder) / 'confirmation-homepage-restore.json').read_text(encoding='utf8'))
                            self.assertEqual({'run': 'test-run', 'settings_present': mode == 'normal', 'image_present': mode == 'normal'}, supplement)
                    self.assertFalse(pod.call_args.kwargs['writable'])
                    release.assert_called_once_with('linux-restore-test-run', 'test-run')

    ##################################################################################################################################################
    # test_unverifiable_cannot_be_approved_as_passedメソッド
    # メールと端末の制限を合格へ置き換えず、未確認の承認番号に含める。
    ##################################################################################################################################################
    def test_unverifiable_cannot_be_approved_as_passed(self):
        from confirmation.run import confirmation_suite as suite
        items = suite.catalog()
        limits = suite.SCREEN_RECORDS
        self.assertEqual({'W01-12','W01-15','W01-16','W01-17'}, limits)
        record = {'schema': 1, 'identity': {}, 'cleanup': True, 'items': {row['id']: {'status': '未実施' if row['id'] in limits else 'OK', 'reason': row['limitation'], 'phase': row['phase']} for row in items}}
        self.assertTrue(suite.permit(record, {}, list(limits), timed=True))
        with self.assertRaises(suite.SetupError):
            suite.permit(record, {}, list(limits))
        record['items']['W01-15']['status'] = 'OK'
        with self.assertRaises(suite.SetupError):
            suite.permit(record, {}, list(limits - {'W01-15'}))

    ##################################################################################################################################################
    # test_display_comparator_executes_javascriptメソッド
    # 配備するブラウザー比較式そのものを実行し、表示値の違いを検出する。
    ##################################################################################################################################################
    def test_display_comparator_executes_javascript(self):
        import subprocess
        from confirmation.external.confirmation_screen_worker import homepage_information
        expression = next(value for value in homepage_information.__code__.co_consts if isinstance(value, str) and value.startswith('data =>'))
        fixture = '''const compare=EXPRESSION;
const data={weather:{value:{current:{temperature_2m:12},daily:Array.from({length:7},()=>({temperature_2m_max:15,temperature_2m_min:5}))}},news:{value:[{title:'fixture',url:'https://example.invalid/'}]}};
global.window={homepageDisplay:{links:Array.from({length:29},(_,i)=>({id:'item'+i,visible:true,url:'https://example.invalid/'}))}};
const rows={'.service':Array(29).fill({}),'.service a[href]':Array(29).fill({href:'https://example.invalid/',target:'_blank',rel:'noopener'}),'.days .today':[{}],'.days span':Array(42).fill({}),'.news-headline a':[{textContent:'fixture',href:'https://example.invalid/'}],'.forecast .high':Array(7).fill({textContent:'15.0°C'}),'.forecast .low':Array(7).fill({textContent:'5.0°C'})};
const text={'.temperature':'12°C','.current':new Intl.DateTimeFormat('ja-JP',{timeZone:'Asia/Tokyo',year:'numeric',month:'long',day:'numeric',weekday:'short'}).format(new Date())};
const date=new Intl.DateTimeFormat('sv-SE',{timeZone:'Asia/Tokyo'}).format(new Date()).split('-').map(Number);rows['.days span']=Array(7+Math.ceil((new Date(Date.UTC(date[0],date[1]-1,1)).getUTCDay()+new Date(Date.UTC(date[0],date[1],0)).getUTCDate())/7)*7).fill({});
global.document={querySelector:s=>({textContent:text[s]}),querySelectorAll:s=>rows[s],getElementById:id=>({querySelector:s=>({href:'https://example.invalid/'})})};
if(!compare(data)) process.exit(2);
for(const selector of ['.temperature','.current']) {const saved=text[selector];text[selector]='wrong';if(compare(data))process.exit(3);text[selector]=saved;}
for(const selector of ['.news-headline a','.forecast .high','.days .today','.service a[href]']) {const saved=rows[selector];rows[selector]=[];if(compare(data))process.exit(4);rows[selector]=saved;}
data.music=false;
const card=window.homepageDisplay.links[0];card.id='navidrome';
if(!compare(data))process.exit(8);
card.url='';
rows['.service a[href]'].pop();
if(compare(data))process.exit(5);
const original=document.getElementById;
document.getElementById=id=>id==='navidrome'?{querySelector:()=>null}:original(id);
if(!compare(data))process.exit(6);
data.music=true;
if(compare(data))process.exit(7);
'''.replace('EXPRESSION', '(' + expression + ')')
        completed = subprocess.run(['node', '-e', fixture], capture_output=True, timeout=10)
        self.assertEqual(0, completed.returncode, completed.stderr.decode(errors='replace'))

    ##################################################################################################################################################
    # test_external_routes_do_not_follow_accessメソッド
    # 本人確認先・到達不能・内容露出と公開画面の転送を区別する。
    ##################################################################################################################################################
    def test_external_routes_do_not_follow_access(self):
        import urllib.error
        from confirmation.external import confirmation_external_worker as worker
        for code, destination, expected in [(302,'https://fixture.cloudflareaccess.com/cdn-cgi/access/login','OK'), (302,'https://other.invalid/cdn-cgi/access/login','NG'), (403,'','NG'), (200,'','NG')]:
            with self.subTest(code=code, destination=destination), patch.object(worker.urllib.request, 'build_opener') as opener:
                if code != 200:
                    opener.return_value.open.side_effect = urllib.error.HTTPError('https://example.invalid',code,'fixture',{'Location':destination},None)
                self.assertEqual(expected, worker.access_redirect('https://example.invalid', 'fixture.cloudflareaccess.com'))
                if code == 200:
                    opener.return_value.open.return_value.__enter__.return_value.read.assert_not_called()
        with patch.object(worker.urllib.request, 'build_opener') as opener:
            opener.return_value.open.side_effect = TimeoutError()
            self.assertEqual('未確認',worker.access_redirect('https://example.invalid','fixture.cloudflareaccess.com'))
        web = {str(i): 'https://public' + str(i) + '.invalid/' for i in range(4)}
        management = {str(i): 'https://admin' + str(i) + '.invalid' for i in range(10)}
        plan = {'web': web, 'game': 'fixture.invalid', 'open': True, 'deadline': time.time()+900, 'private_ports': {}, 'allowed_tcp': [], 'management': management, 'access_team': 'fixture.cloudflareaccess.com', 'run': 'fixture'}
        with patch.object(worker, 'scan', return_value='OK'), patch.object(worker, 'tcp', side_effect=lambda host, port: 'open' if port == 25565 else 'closed') as tcp, patch.object(worker, 'http', return_value='open') as http, patch.object(worker, 'udp_control', return_value=False), patch.object(worker, 'access_redirect', return_value='OK') as probe:
            self.assertEqual('OK', worker.run(plan)['checks']['S02-12'])
            self.assertEqual(30, sum(len(c.args) == 2 for c in probe.call_args_list))
            self.assertEqual(10, sum(len(c.args) == 3 and 'CF_Authorization=' in c.args[2]['Cookie'] for c in probe.call_args_list))
            self.assertEqual(8, http.call_count)
            self.assertEqual(14, len({c.args[0] for c in tcp.call_args_list if c.args[1] == 9002}))
            probe.side_effect = ['OK']*29 + ['NG'] + ['OK']*10
            self.assertEqual('NG', worker.run(plan)['checks']['S02-12'])
            probe.side_effect = None
            tcp.side_effect = lambda h, p: 'open' if h == 'public1.invalid' else 'closed'
            self.assertEqual('NG', worker.run(plan)['checks']['S02-12'])
            tcp.side_effect = None
            tcp.return_value = 'unknown'
            self.assertEqual('未確認', worker.run(plan)['checks']['S02-12'])

    ##################################################################################################################################################
    # test_direct_rejection_and_unknownメソッド
    # 肯定応答がある場合だけ無応答を拒否とし、内容露出と無関係な応答を分ける。
    ##################################################################################################################################################
    def test_direct_rejection_and_unknown(self):
        import urllib.request
        import urllib.error
        from network import homepage_public
        for mode in ('normal','exposed','unreadable','unrelated'):
            response = MagicMock()
            response.__enter__.return_value.status = 200
            errors = [urllib.error.HTTPError('http://fixture.invalid',403,'fixture',{},None) for _ in range(5)]
            if mode == 'exposed': errors[2] = response
            if mode == 'unreadable': errors[2] = TimeoutError()
            if mode == 'unrelated': errors[2] = urllib.error.HTTPError('http://fixture.invalid',404,'fixture',{},None)
            with self.subTest(mode=mode), patch.object(subject,'kubectl',return_value=SimpleNamespace(stdout=json.dumps({'spec':{'clusterIP':'192.0.2.1'}}))), patch.object(homepage_public,'hostnames',return_value={'homepage_settings':'fixture.invalid'}),patch.object(urllib.request,'build_opener') as opener:
                opener.return_value.open.side_effect=[response,response,response]+errors
                self.assertEqual({'W01-13':mode in ('normal','unreadable')},subject.direct_denied({'network':{'service_ips':{'homepage':'192.0.2.2'}}}))
                response.__enter__.return_value.read.assert_not_called()

    ##################################################################################################################################################
    # test_status_view_requires_new_sample_and_matching_colorメソッド
    # 丸の値と実色、操作後の時刻を照合し、古い値や取得失敗を成功にしない。
    ##################################################################################################################################################
    def test_status_view_requires_new_sample_and_matching_color(self):
        from confirmation.external import confirmation_screen_worker as worker
        from datetime import datetime, timezone
        for mode in ('normal','color','old','unreadable','missing'):
            page=MagicMock()
            page.request.get.return_value.status=200
            now=time.time()
            page.request.get.return_value.json.return_value=[{'id':name,'state':'down','checkedAt':datetime.fromtimestamp(now-100 if mode=='old' else now,timezone.utc).isoformat()} for name in (('bluemap1',) if mode=='missing' else ('bluemap1','bluemap2'))]
            badge=page.locator.return_value
            badge.get_attribute.return_value='down'
            badge.evaluate.return_value='rgb(34, 197, 94)' if mode=='color' else 'rgb(239, 68, 68)'
            if mode=='unreadable': page.request.get.side_effect=OSError()
            with self.subTest(mode=mode),patch.object(worker.time,'monotonic',side_effect=[0,1,400]):
                if mode=='unreadable':
                    with self.assertRaises(OSError): worker.homepage_status(page,{'url':'http://fixture.invalid','expected':'down','since':now-1})
                else:
                    self.assertEqual(mode=='normal',worker.homepage_status(page,{'url':'http://fixture.invalid','expected':'down','since':now-1}))
