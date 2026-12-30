######################################################################################################################################################
# ファイル   : test_confirmation_results_lifecycle.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################


"""最新結果、予定、変更の観測と公開境界を模擬して確認する。"""
import contextlib
import copy
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import time
import unittest
from unittest.mock import Mock, patch
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from confirmation.run import confirmation_automatic as auto; from confirmation.run import confirmation_results as results
from confirmation.run.confirmation_suite import catalog
from security.ssh_keys import SetupError
NOTICE = auto.notice


######################################################################################################################################################
# LifecycleTestsクラス
# 確認結果の記録から公開、再開、回収までを検査する。
######################################################################################################################################################
class LifecycleTests(unittest.TestCase):
    ##################################################################################################################################################
    # setUpメソッド
    # 各試験で独立した記録と実行条件を用意する。
    ##################################################################################################################################################
    def setUp(self):
        self.stack = contextlib.ExitStack()
        self.addCleanup(self.stack.close)
        self.state = Path(self.stack.enter_context(tempfile.TemporaryDirectory()))
        self.stack.enter_context(patch.object(auto, 'read', side_effect=lambda p: json.loads(p.read_text(encoding='utf8')) if p.exists() else {}))
        self.write = self.stack.enter_context(patch.object(auto, 'private_write', side_effect=lambda p,v: p.write_bytes(v) if isinstance(v,bytes) else p.write_text(v, encoding='utf8')))
        self.stack.enter_context(patch('core.automation_runtime.private_write', side_effect=lambda p,v: p.write_text(v,encoding='utf8')))
        self.stack.enter_context(patch('confirmation.recovery.confirmation_operations.private_json', side_effect=lambda p: json.loads(p.read_text(encoding='utf8'))))
        self.stack.enter_context(patch.object(auto, 'revision', return_value='a'*40))
        self.notice = self.stack.enter_context(patch.object(auto, 'notice'))

    ##################################################################################################################################################
    # test_latest_keeps_previous_and_single_reasonメソッド
    # 前回の結果と一件の理由が残ることを確認する。
    ##################################################################################################################################################
    def test_latest_keeps_previous_and_single_reason(self):
        results.save_latest({}, self.state, {'H01-01': {'status':'NG','reason':'first'}}, 'weekly', at=100)
        results.save_latest({}, self.state, {'H01-02': 'OK', 'H01-01': '対象なし'}, 'weekly', at=200)
        values = {r['id']:r for r in results.latest(self.state,catalog())}
        self.assertEqual('1970-01-01T00:01:40Z',values['H01-01']['at'])
        self.assertEqual('未実施',values['H01-03']['result'])
        results.save_latest({},self.state,{'H01-01':{'status':'OK','reason':'latest'}},'weekly',at=300)
        raw=(self.state/'confirmation-automatic.json').read_text(encoding='utf8')
        self.assertNotIn('first',raw)
        self.assertEqual(2,len(json.loads(raw)['items']))

    ##################################################################################################################################################
    # test_corrupt_record_one_generation_and_shapeメソッド
    # 記録の破損、世代と形式の不一致を検出する。
    ##################################################################################################################################################
    def test_corrupt_record_one_generation_and_shape(self):
        path=self.state/'confirmation-automatic.json'
        for value in ('broken', '{"items":{"H01-01":"bad"}}', '{"items":{"H01-01":{"status":"OK","at":"bad"}}}', '{"items":{"H01-01":{"status":"OK","commit":"bad"}}}'):
            path.write_text(value,encoding='utf8')
            self.assertEqual({},auto.history({},self.state)['items'])
            self.assertEqual(value,(self.state/'confirmation-automatic-corrupt.json').read_text(encoding='utf8'))
        self.assertEqual(4,self.notice.call_count)

    ##################################################################################################################################################
    # test_unknown_id_does_not_writeメソッド
    # 未知の項目番号で記録を書き換えないことを確認する。
    ##################################################################################################################################################
    def test_unknown_id_does_not_write(self):
        with self.assertRaises(SetupError):
            results.save_latest({},self.state,{'UNKNOWN':'OK'},'command')
        self.assertFalse((self.state/'confirmation-automatic.json').exists())

    ##################################################################################################################################################
    # test_none_is_not_a_new_pass_or_dateメソッド
    # 結果のない項目を新しい合格や日付に更新しないことを確認する。
    ##################################################################################################################################################
    def test_none_is_not_a_new_pass_or_date(self):
        results.save_latest({},self.state,{'H01-01':'OK'},'weekly',at=1)
        with patch.object(auto,'observe',return_value={'H01-01':'対象なし'}),patch.object(auto,'post',return_value={}):
            observed=auto.record({},self.state,'weekly',10)
        self.assertEqual('対象なし',observed['H01-01'])
        self.assertEqual(1,json.loads((self.state/'confirmation-automatic.json').read_text())['items']['H01-01']['at'])
        from confirmation.run import confirmation_suite as suite
        source = dict(uid='cluster', settings='same')
        settings = dict(features=dict(smb=False))
        items = [item for item in suite.catalog() if item['id'] in suite.MUSIC_ITEMS]
        disabled = suite.inactive_screens(settings, items)
        record = dict(identity=dict(catalog=auto.catalog_digest(), settings_sha256='same'), items={key: dict(status='未確認') for key in disabled})
        with patch.object(auto, 'environment', return_value=source), patch.object(suite.time, 'time', return_value=30):
            results.save_latest({}, self.state, dict.fromkeys(disabled, 'OK'), 'command', at=10)
            results.save_latest(settings, self.state, disabled, 'command', at=20)
            self.assertTrue(all(auto.history({}, self.state)['items'][key]['at'] == 10 for key in disabled))
            suite.merge_observations(self.state, record, items)
            self.assertEqual({'未確認'}, {row['status'] for row in record['items'].values()})
            results.save_latest({}, self.state, dict.fromkeys(disabled, 'OK'), 'command', at=25)
            suite.merge_observations(self.state, record, items)
            self.assertEqual({'OK'}, {row['status'] for row in record['items'].values()})

    ##################################################################################################################################################
    # test_weekly_duplicate_skips_only_schedule_and_failed_run_retriesメソッド
    # 週次の重複を予定実行だけで抑え、失敗後は再試行することを確認する。
    ##################################################################################################################################################
    def test_weekly_duplicate_skips_only_schedule_and_failed_run_retries(self):
        path=self.state/'confirmation-automatic.json'
        path.write_text(json.dumps({'catalog':auto.catalog_digest(),'last_weekly':time.time(),'items':{}}))
        with patch.object(auto,'schedule_due',return_value=True),patch.object(auto,'record',return_value={}) as record,patch.object(auto,'pr_results'),patch('confirmation.recovery.confirmation_cleanup.cleanup'),patch.dict(os.environ,{'LINUX_CONFIRMATION':'scheduled'}):
            self.assertEqual({},auto.run({},self.state,locked=True))
            record.assert_not_called()
            with patch.dict(os.environ,{'LINUX_CONFIRMATION':'manual'}):
                auto.run({},self.state,locked=True)
            record.assert_called_once()
        with patch.object(auto,'observe',return_value={'H01-01':'NG'}),patch.object(auto,'post',return_value={}):
            previous=json.loads(path.read_text())['last_weekly']
            auto.record({},self.state,'weekly',1)
            self.assertEqual(previous,json.loads(path.read_text())['last_weekly'])

    ##################################################################################################################################################
    # test_notice_identity_uses_all_items_and_independent_typesメソッド
    # 通知の識別に全項目を使い、種類ごとに区別することを確認する。
    ##################################################################################################################################################
    def test_notice_identity_uses_all_items_and_independent_types(self):
        from maintenance import health_operations
        from confirmation.run.confirmation_automatic import notice
        # setUpで模擬した通知を別に保持した参照から元の関数に戻す。
        with patch.object(health_operations,'security_notify') as notify:
            for message,key in [('first','A'),('other','B'),('first','A'),('first','C'),('other','B')]:
                NOTICE({},self.state,message,identity=key)
        self.assertEqual(3,notify.call_count)
        results.save_latest({},self.state,{'H01-01':'未確認','H01-02':'OK'},'weekly',at=1)
        with patch.object(auto,'observe',return_value={'H01-01':'OK','H01-02':'未確認'}),patch.object(auto,'post',return_value={}):
            auto.record({},self.state,'weekly',1)
        self.notice.assert_called_once()
        self.assertIn('H01-02',self.notice.call_args.args[2])
        self.assertNotIn('H01-01',self.notice.call_args.kwargs['identity'])

    ##################################################################################################################################################
    # test_watch_grace_and_repository_recreationメソッド
    # 監視の猶予とリポジトリ再作成時の判定を確認する。
    ##################################################################################################################################################
    def test_watch_grace_and_repository_recreation(self):
        from versions import version_health
        now=time.time()
        (self.state/'confirmation-schedules.json').write_text(json.dumps({'first_seen':now-20*86400,'repository_id':1}))
        with patch.object(version_health,'github',side_effect=[{'id':2},{'workflow_runs':[]}]) as api,patch('confirmation.recovery.confirmation_cleanup.cleanup'):
            auto.watch({},self.state)
        self.notice.assert_not_called()
        self.assertEqual(2,api.call_count)
        self.assertGreaterEqual(json.loads((self.state/'confirmation-schedules.json').read_text())['first_seen'],now)

    ##################################################################################################################################################
    # test_publication_failure_not_hidden_by_first_schedule_graceメソッド
    # 初回予定の前でも実際の登録失敗を通知し、猶予は欠落だけに適用する。
    ##################################################################################################################################################
    def test_publication_failure_not_hidden_by_first_schedule_grace(self):
        from versions import version_health
        with patch.object(version_health, 'github', side_effect=[{'id':2},{'workflow_runs':[{'conclusion':'failure'}]}]), patch('confirmation.recovery.confirmation_cleanup.cleanup'):
            auto.watch({}, self.state)
        self.notice.assert_called_once()
        saved = json.loads((self.state/'confirmation-schedules.json').read_text())
        self.assertEqual(['result-publication'], saved['missing'])

    ##################################################################################################################################################
    # test_first_deadline_is_after_schedule_with_graceメソッド
    # 最初の期限に予定時刻からの猶予を含めることを確認する。
    ##################################################################################################################################################
    def test_first_deadline_is_after_schedule_with_grace(self):
        from datetime import datetime,timezone
        start=datetime(2026,12,30,0,0,tzinfo=timezone.utc).timestamp()
        due=auto.first_due('confirmation-production.yml',start)
        from maintenance import schedules
        self.assertEqual(schedules.deadline(start), due)
        self.assertEqual(datetime(2026,12,31,4,55,tzinfo=timezone.utc).timestamp(), due)
        self.assertEqual(start+21600,auto.first_due('public-health.yml',start))

    ##################################################################################################################################################
    # test_reboot_before_resume_and_actual_compareメソッド
    # 再起動と再開の前後で実際の状態を比較することを確認する。
    ##################################################################################################################################################
    def test_reboot_before_resume_and_actual_compare(self):
        from confirmation.run import confirmation_readonly as read
        before={'published':'a'*32,'boots':{'ubuntu-101':'old','ubuntu-201':'old','ubuntu-301':'old'},'routes':{},'music':'same','cephfs':'same'}
        from validate.confirmation.run.test_confirmation_records import evidence, sample, BOOT
        before['cephfs'] = sample()
        after=copy.deepcopy(before);after['boots']={key:BOOT for key in before['boots']}
        with patch.object(read,'snapshot',return_value=before) as snap:
            context=auto.prepare({},self.state,'reboot-vms')
            (self.state/'reboot-vms-pending.json').write_text('{}')
            resumed=auto.prepare({},self.state,'reboot-vms')
            self.assertEqual(context,resumed);snap.assert_called_once()
        hosts = {name: {**evidence(before['published']), 'before_boots': before['boots'], 'healthy_boots': dict(before['boots'], **{name: BOOT})} for name in before['boots']}
        hosts['ubuntu-201']['delivered'] = True
        (self.state/'reboot-vms-complete.json').write_text(json.dumps({'complete':list(before['boots']), 'hosts': hosts}))
        with patch.object(read,'snapshot',return_value=after):
            self.assertTrue(all(v=='OK' for v in auto.post({},self.state,'reboot-vms',context['started'],context).values()))
            after['published']='closed'
            result=auto.post({},self.state,'reboot-vms',context['started'],context)
            self.assertTrue(all(result[key]=='NG' for key in ('H05-01','H05-02','H05-03')))
            context['snapshot']['published']='closed'
            for detail in hosts.values():
                detail.update(evidence('closed'))
            (self.state/'reboot-vms-complete.json').write_text(json.dumps({'complete':list(before['boots']), 'hosts': hosts}))
            self.assertTrue(all(v=='OK' for v in auto.post({},self.state,'reboot-vms',context['started'],context).values()))
            after['music']='different'
            self.assertEqual('NG',auto.post({},self.state,'reboot-vms',context['started'],context)['K04-03'])
        with patch.object(read,'snapshot',side_effect=OSError()):
            self.assertTrue(all(v=='NG' for v in auto.post({},self.state,'reboot-vms',context['started'],context).values()))

    ##################################################################################################################################################
    # test_game_hooks_no_second_stop_and_periodic_cleanupメソッド
    # ゲームを二重に止めず、定期処理で回収することを確認する。
    ##################################################################################################################################################
    def test_game_hooks_no_second_stop_and_periodic_cleanup(self):
        from confirmation.game import confirmation_game_operations as game; from confirmation.configuration import confirmation_versions as versions
        (self.state/'minecraft-control.json').write_text('{}')
        with patch.object(game,'probe',return_value={'M08-01':True}) as probe,patch.object(game,'exercise') as exercise:
            self.assertEqual({'M08-01':'OK','W01-11':'未確認'},auto.post({},self.state,'minecraft-stop',0,{}))
            exercise.assert_not_called();probe.assert_called_once()
        with patch.object(game,'probe',return_value={'M08-02':True}),patch.object(versions,'periodic',return_value={'O10-02':True}):
            self.assertEqual({'M08-02':'OK','O10-02':'OK','W01-11':'未確認'},auto.post({},self.state,'minecraft-start',0,{}))
        with patch.object(game,'probe',side_effect=OSError()):
            self.assertTrue(all(v=='NG' for v in auto.post({},self.state,'minecraft-start',0,{}).values()))

    ##################################################################################################################################################
    # test_resource_observation_difference_read_failure_resumeメソッド
    # 資源の差異、読取り失敗、再開時の判定を確認する。
    ##################################################################################################################################################
    def test_resource_observation_difference_read_failure_resume(self):
        from confirmation.game import confirmation_game_operations as game
        with patch.object(game,'private_json',side_effect=lambda p:json.loads(p.read_text())),patch.object(game,'private_write',side_effect=lambda p,v:p.write_text(v)):
            for scenario in ('same','different','unreadable'):
                values=['a','a' if scenario=='same' else 'b']
                with patch.object(game,'ordinary_world',side_effect=OSError() if scenario=='unreadable' else values):
                    game.resource_observation(self.state,scenario,'server','before')
                    game.resource_observation(self.state,scenario,'server','after')
                saved=json.loads((self.state/'confirmation-resource-auto.json').read_text())
                if scenario=='unreadable':
                    self.assertTrue(saved['failed'])
                else:
                    self.assertEqual(scenario=='same',saved['results']['server'])
            with patch.object(game,'ordinary_world',return_value='a') as world:
                game.resource_observation(self.state,'new','server','before')
                game.resource_observation(self.state,'new','server','before')
                world.assert_called_once()

    ##################################################################################################################################################
    # test_readonly_login_has_no_post_or_play_and_requires_cleanupメソッド
    # 読取り専用のログインで投稿や再生を行わず、回収を必須とすることを確認する。
    ##################################################################################################################################################
    def test_readonly_login_has_no_post_or_play_and_requires_cleanup(self):
        from confirmation.external import confirmation_screen as screen
        payload={'phase':'画面とゲーム','targets':{'navidrome':{'user':'synthetic','password':'synthetic'}}}
        with patch.object(screen,'configuration',return_value=payload),patch.object(screen,'run_browser',return_value={'cleanup':True,'checks':{'W03-01':True,'W03-02':True}}) as browser:
            self.assertEqual({'W03-01':True},screen.login_only({}))
            self.assertTrue(browser.call_args.args[1]['readonly'])
            browser.return_value['cleanup']=False
            with self.assertRaises(SetupError):
                screen.login_only({})
            browser.side_effect=OSError()
            with self.assertRaises(OSError):
                screen.login_only({})

    ##################################################################################################################################################
    # test_empty_proposal_is_observed_not_missing_responseメソッド
    # 空の提案と応答の欠落を区別することを確認する。
    ##################################################################################################################################################
    def test_empty_proposal_is_observed_not_missing_response(self):
        from confirmation.configuration import confirmation_proposals as source
        marker={'schema':1,'test_run':'test-'+'a'*32,'commit':'b'*40,'started':1,'prior':0,'observed':[]}
        run={'id':2,'head_sha':'b'*40,'created_at':'2027-01-03T00:00:00Z'}
        with patch.object(source,'private_json',return_value=marker),patch.object(source,'latest',return_value=(run,None)),patch.object(source,'artifact',return_value={'components':[{'status':'unchanged'}]}) as artifact:
            self.assertTrue(all(row['status']=='対象なし' for row in source.observe({},self.state,filename='confirmation-proposal-auto.json').values()))
            artifact.return_value={'components':[{'status':'held-fetch-or-compatibility'}]}
            self.assertTrue(all(row['status']=='未確認' for row in source.observe({},self.state,filename='confirmation-proposal-auto.json').values()))
            artifact.side_effect=OSError()
            with self.assertRaises(OSError):
                source.observe({},self.state,filename='confirmation-proposal-auto.json')

    ##################################################################################################################################################
    # test_csv_publish_failure_cannot_mutate_local_stateメソッド
    # CSV公開失敗時に手元の記録が変わらないことを確認する。
    ##################################################################################################################################################
    def test_csv_publish_failure_cannot_mutate_local_state(self):
        marker=self.state/'confirmation-automatic.json';marker.write_text('local-result')
        api=Mock(side_effect=OSError())
        with self.assertRaises(OSError):
            results.publish([],catalog(),api)
        self.assertEqual('local-result',marker.read_text())
        self.assertEqual('GET',api.call_args.args[0])

    ##################################################################################################################################################
    # test_memory_pod_after_failure_is_deleted_and_verifiedメソッド
    # 失敗後にメモリー上のPodを削除し、消えたことを確認する。
    ##################################################################################################################################################
    def test_memory_pod_after_failure_is_deleted_and_verified(self):
        from core import browser_runtime as browser
        commands=[]

        ##############################################################################################################################################
        # command 関数
        # Podの作成、失敗、削除後の照会を模擬する。
        ##############################################################################################################################################
        def command(*args,**kwargs):
            commands.append((args,kwargs))
            if 'create' in args:
                raise OSError()
            return Mock(stdout=b'')
        with patch.object(browser,'kubectl',side_effect=command):
            with self.assertRaises(OSError):
                browser.run_browser('',{})
        spec=json.loads(commands[0][1]['data'])
        self.assertEqual('Memory',spec['spec']['volumes'][0]['emptyDir']['medium'])
        self.assertFalse(spec['spec']['automountServiceAccountToken'])
        self.assertTrue(any('delete' in args for args,_ in commands))
        self.assertTrue(any('get' in args for args,_ in commands))

    ##################################################################################################################################################
    # test_catalog_single_source_and_pr_mappingメソッド
    # 項目の原本とPRの検査番号の対応を確認する。
    ##################################################################################################################################################
    def test_catalog_single_source_and_pr_mapping(self):
        from confirmation.run.confirmation_scenarios import SCENARIOS
        import yaml
        root=Path(__file__).resolve().parents[5]
        self.assertFalse((root/'docs/confirmation-test.xlsx').exists())
        self.assertFalse((root/'platforms/setup/tools/confirmation_items.json').exists())
        items=catalog()
        self.assertEqual(len(items),len({item['id'] for item in items}))
        self.assertTrue({i['id'] for i in items if i['execution_class']=='自動（PR）'} <= set(SCENARIOS))
        for item in items:
            self.assertTrue(all(isinstance(item[key],str) and item[key] for key in ('id','category','requirement','description')))
            self.assertTrue(item['requirement'].endswith('できること'))
        self.assertEqual(len(items)+1,len(results.csv_bytes([],items).splitlines()))

    ##################################################################################################################################################
    # test_old_spreadsheet_and_compressed_content_are_rejectedメソッド
    # 旧表計算形式と圧縮した内容の拒否を確認する。
    ##################################################################################################################################################
    def test_old_spreadsheet_and_compressed_content_are_rejected(self):
        from core import private_output
        from validate import validate_publication
        for value in (b'not-excel',b'PK\x03\x04synthetic'):
            self.assertIn('unsupported-spreadsheet',validate_publication.inspect('docs/old.xlsx',value))
        with self.assertRaises(SetupError):
            private_output.check_public_values(b'PK\x03\x04synthetic',{'password':'synthetic'})

    ##################################################################################################################################################
    # test_publisher_job_permissions_and_no_main_pushメソッド
    # 公開ジョブの権限とmainへの書込み禁止を確認する。
    ##################################################################################################################################################
    def test_publisher_job_permissions_and_no_main_push(self):
        import yaml
        root=Path(__file__).resolve().parents[5]
        workflow=yaml.safe_load(((Path(__file__).resolve().parents[5] / '.github/workflows/confirmation-production.yml')).read_text(encoding='utf8'))
        self.assertEqual({'contents': 'read'}, workflow['permissions'])
        self.assertEqual({'badge'}, set(workflow['jobs']))
        self.assertIn("refs/heads/main", workflow['jobs']['badge']['if'])
        self.assertEqual({'schedule', 'workflow_dispatch'}, set(workflow[True]))
        app=(root/'platforms/setup/operations.py').read_text(encoding='utf8')
        from maintenance.schedules import JOBS, SLOTS
        self.assertIn('from maintenance.schedules import JOBS', app)
        calendar, = [value for name, _, value in JOBS if name == 'confirmation']
        self.assertEqual([f'Thu *-*-* {h:02}:{m:02}:00 Asia/Tokyo' for h,m in SLOTS], calendar.split('\nOnCalendar='))
        self.assertIn('linux-confirmation.timer',app)
        self.assertIn('ConditionPathExists={state}/operations-ready',app)

    ##################################################################################################################################################
    # test_handover_memory_key_and_failed_denial_cleanupメソッド
    # 引継ぎ用の鍵をメモリーで扱い、拒否の確認失敗後も回収することを確認する。
    ##################################################################################################################################################
    def test_handover_memory_key_and_failed_denial_cleanup(self):
        from confirmation.recovery import confirmation_handover as handover
        hosts=[{'name':name,'user':'fixture','ip':'fixture'} for name in [*(f'pve-0{i}' for i in range(1,7)),'ubuntu-101','ubuntu-201','ubuntu-301']]
        connection=Mock(state=self.state,setup_key=self.state/'setup-key',known_hosts=self.state/'known_hosts')
        connection.setup_key.write_bytes(b'synthetic-key')
        connection.with_key.return_value=Mock(returncode=0)
        for host in hosts:
            path=self.state/'login-keys'/host['name']/'id_ed25519.pub'
            path.parent.mkdir(parents=True)
            path.write_text('login-'+host['name'])
        for failure in ('none','denial','unreadable'):
            ##########################################################################################################################################
            # answer 関数
            # 引継ぎ時の認証応答と失敗を模擬する。
            ##########################################################################################################################################
            def answer(host,script,key):
                if 'id_ed25519.pub' in script:
                    return Mock(returncode=0,stdout='control')
                if script=='true\n':
                    return Mock(returncode=255 if failure!='denial' else 0,stderr='Permission denied (publickey).')
                if failure=='unreadable':
                    raise OSError()
                return Mock(returncode=0,stdout='control\nlogin-'+host['name'])
            strict=Mock();strict.with_key.side_effect=answer
            with patch.object(handover,'Connection',return_value=strict),patch.object(handover.os,'memfd_create',return_value=99,create=True),patch.object(handover.os,'fchmod',create=True),patch.object(handover.os,'write'),patch.object(handover.os,'lseek'),patch.object(handover.os,'close') as close,patch('core.automation_runtime.private_write'):
                values=handover.verify(connection,hosts,hosts[6])
                self.assertEqual({'OK' if failure=='none' else 'NG' if failure=='denial' else '未確認'},set(values.values()))
                close.assert_called_once_with(99)
        self.assertEqual(b'synthetic-key',connection.setup_key.read_bytes())
        self.assertFalse(any(p.name.startswith('old-key') for p in self.state.rglob('*')))

    ##################################################################################################################################################
    # test_settings_return_cycle_difference_auth_and_cleanupメソッド
    # 設定復帰時の差異、認証と記録の回収を確認する。
    ##################################################################################################################################################
    def test_settings_return_cycle_difference_auth_and_cleanup(self):
        from confirmation.configuration import confirmation_settings_cycle as cycle; from confirmation.recovery import confirmation_compare as compare; from confirmation.run import confirmation_collect as collect
        original={'github':{'token':'one'},'cloudflare':{'api_token':'one'},'discord':{'url':'one'},'smb':{'password':'one'}}
        changed=copy.deepcopy(original);changed['github']['token']='two'
        for bad in (False,True):
            with patch.object(cycle,'private_json',side_effect=lambda p:json.loads(p.read_text())),patch.object(compare,'private_json',side_effect=lambda p:json.loads(p.read_text())),patch.object(compare,'private_write',side_effect=lambda p,v:p.write_text(v,encoding='utf8')),patch.object(cycle,'private_write',side_effect=lambda p,v:p.write_text(v,encoding='utf8')),patch.object(collect,'configuration',side_effect=lambda settings, state:{'settings':lambda:settings,'fixture':lambda:'same'}),patch.object(collect,'physical_auth',return_value={key:True for key in cycle.NUMBERS[:3]}),patch.object(collect,'service_auth',return_value={key:not bad for key in cycle.NUMBERS[3:]}):
                saved=cycle.prepare(original,self.state,'a'*40)
                self.assertEqual(saved,cycle.prepare(original,self.state,'a'*40))
                self.assertEqual({'対象なし'},set(cycle.observe(changed,self.state,original,'a'*40).values()))
                values=cycle.observe(original,self.state,changed,'a'*40)
                self.assertEqual('NG' if bad else 'OK',values['O13-04'])
                cycle.finish(self.state)
                self.assertFalse((self.state/'confirmation-settings-cycle').exists())

    ##################################################################################################################################################
    # test_settings_interrupted_denial_not_repeatedメソッド
    # 中断した拒否試験を繰り返さないことを確認する。
    ##################################################################################################################################################
    def test_settings_interrupted_denial_not_repeated(self):
        from confirmation.configuration import confirmation_settings_cycle as cycle
        folder=cycle.folder(self.state);run='test-'+'a'*32
        (folder/'cycle.json').write_text(json.dumps({'purpose':'settings-restore','run':run}))
        stem='confirmation-compare-'+run+'-configuration'
        from confirmation.recovery.confirmation_compare import encoded
        key=b'a'*32
        (folder/(stem+'.key.json')).write_text(json.dumps({'key':key.hex()}))
        (folder/(stem+'.before.json')).write_text(json.dumps({'unreadable':[],'values':{'settings':encoded({},key)}}))
        (folder/'attempted.json').write_text('{}')
        with patch.object(cycle,'private_json',side_effect=lambda p:json.loads(p.read_text())),patch.object(cycle.collect,'physical_auth') as auth:
            self.assertEqual({'未確認'},set(cycle.observe({},self.state,{},'a'*40).values()))
            auth.assert_not_called()
            cycle.finish(self.state)

    ##################################################################################################################################################
    # test_construction_before_after_and_read_failureメソッド
    # 構築前後の照合と読取り失敗時の判定を確認する。
    ##################################################################################################################################################
    def test_construction_before_after_and_read_failure(self):
        from confirmation.run import confirmation_build as build
        connection=Mock(state=self.state)
        connection.with_key.return_value=Mock(returncode=0)
        hosts=[{'name':'ubuntu-101'}]
        with patch.object(build,'private_write',side_effect=lambda p,v:p.write_text(v)),patch.object(build,'private_json',side_effect=lambda p:json.loads(p.read_text())),patch.object(build,'capture',return_value={'status':'OK'}) as capture:
            build.observe(connection,hosts,{},'a'*40,'before')
            self.assertEqual('OK',build.observe(connection,hosts,{},'a'*40,'after')['H02-01'])
            self.assertFalse((self.state/'confirmation-protected').exists())
            self.assertEqual(2,capture.call_count)
            capture.side_effect=OSError()
            self.assertEqual('未確認',build.observe(connection,hosts,{},'a'*40,'after')['H02-01'])

    ##################################################################################################################################################
    # test_pr_results_use_original_commit_and_dateメソッド
    # PRの結果に元のコミットと日付を使うことを確認する。
    ##################################################################################################################################################
    def test_pr_results_use_original_commit_and_date(self):
        from versions import version_health; import yaml
        root=Path(__file__).resolve().parents[5]
        definition=yaml.safe_load(((Path(__file__).resolve().parents[5] / '.github/workflows/validate.yml')).read_text(encoding='utf8'))
        jobs=[{'name':v.get('name',k),'conclusion':'success'} for k,v in definition['jobs'].items() if k not in ('codeql', 'codeql-main')]
        jobs.append({'name':'CodeQL review ()','conclusion':'skipped'})
        jobs.extend({'name':'CodeQL ('+lang+')','conclusion':'success'} for lang in ('actions','java-kotlin','javascript-typescript','python'))
        run={'id':7,'head_sha':'a'*40,'head_branch':'main','event':'push','status':'completed','conclusion':'success','updated_at':'2027-01-03T00:00:00Z'}
        with patch('security.review_checks.windows_result', return_value=True) as windows, patch.object(version_health,'github',side_effect=lambda settings,path:{'workflow_runs':[run]} if '/workflows/' in path else {'total_count':len(jobs),'jobs':jobs}):
            auto.pr_results({},self.state)
            data=json.loads((self.state/'confirmation-automatic.json').read_text())
            self.assertEqual(sum(row['execution_class'] == '自動（PR）' for row in catalog()), len(data['items']))
            self.assertIn('N05-03', data['items'])
            for key, row in data['items'].items():
                self.assertEqual('OK', row['status'])
            self.assertTrue({'S07-04','S07-05'} <= set(data['items']))
            self.assertEqual({'a'*40},{r['commit'] for r in data['items'].values()})
            windows.return_value = None
            auto.pr_results({},self.state)
            rows = json.loads((self.state/'confirmation-automatic.json').read_text())['items']
            self.assertEqual('未確認', rows['S07-04']['status'])
            self.assertEqual('OK', rows['N05-03']['status'])
            jobs[-1]['conclusion']='skipped'
            auto.pr_results({},self.state)
            self.assertEqual({'NG'},{r['status'] for r in json.loads((self.state/'confirmation-automatic.json').read_text())['items'].values()})
            jobs[-1]['conclusion']='success'
            jobs[0]['conclusion']='skipped'
            auto.pr_results({},self.state)
            data=json.loads((self.state/'confirmation-automatic.json').read_text())
            self.assertEqual({'NG'},{r['status'] for r in data['items'].values()})

    ##################################################################################################################################################
    # test_screen_cliメソッド
    # 画面確認の番号と合否だけを受け付け、公開承認を失効させて送信を予約する。
    ##################################################################################################################################################
    def test_screen_cli(self):
        from confirmation.run import confirmation_suite as suite
        state = self.state / '.local/state/linux-setup'
        state.mkdir(parents=True)
        ready = state / 'confirmation-ready.json'
        ready.touch()
        argv = ['confirmation-test', '--screen-result', 'W01-17', 'NG']
        self.stack.enter_context(patch.object(sys, 'argv', argv))
        self.stack.enter_context(patch.dict(sys.modules, {'fcntl': Mock(LOCK_EX=1, LOCK_NB=2)}))
        self.stack.enter_context(patch('signal.signal'))
        self.stack.enter_context(patch('core.operation_lock.acquire'))
        self.stack.enter_context(patch('core.automation_runtime.load_settings', return_value={}))
        self.stack.enter_context(patch('core.automation_runtime.require_controller'))
        self.stack.enter_context(patch.object(suite, 'private_write', self.write))
        self.stack.enter_context(patch.object(Path, 'home', return_value=self.state))
        self.stack.enter_context(patch.object(auto, 'environment', return_value=dict(uid='cluster', settings='digest')))
        self.assertEqual(0, suite.main())
        self.assertFalse(ready.exists())
        self.assertTrue((state / 'confirmation-publication.json').exists())
        rows = auto.history({}, state)['items']
        self.assertEqual(['W01-17'], list(rows))
        self.assertEqual('NG', rows['W01-17']['status'])
        for args in [('H01-01', 'OK'), ('W01-17', 'text'), ('W01-17', 'OK', '--plan')]:
            argv[2:] = args
            with self.assertRaises(SystemExit), contextlib.redirect_stderr(io.StringIO()):
                suite.main()
        self.assertEqual(rows, auto.history({}, state)['items'])
        items = [item for item in catalog() if item['id'] == 'W01-17']
        record = dict(identity=dict(catalog=auto.catalog_digest(), settings_sha256='digest'), items={'W01-17': {}})
        suite.merge_observations(state, record, items)
        self.assertEqual('NG', record['items']['W01-17']['status'])
        argv[2:] = ['W01-17', 'OK']
        self.assertEqual(0, suite.main())
        suite.merge_observations(state, record, items)
        self.assertEqual('OK', record['items']['W01-17']['status'])

    ##################################################################################################################################################
    # test_screen_recordsメソッド
    # 画面の確認は同じ版と環境の番号と結果だけを取り込む。
    ##################################################################################################################################################
    def test_screen_records(self):
        from confirmation.run import confirmation_suite as suite
        from confirmation.recovery.confirmation_handover import record_script
        source = dict(uid='cluster', settings='digest')
        self.stack.enter_context(patch.object(auto, 'environment', return_value=source))
        values = dict.fromkeys(suite.SCREEN_RECORDS, 'OK')
        path = self.state / 'confirmation-automatic.json'
        items = [item for item in catalog() if item['id'] in values]
        self.assertEqual(4, len(items))
        self.assertTrue(all(row['result'] == '未実施' and not row['at'] and not row['commit'] for row in results.latest(self.state, items)))
        with self.assertRaises(SetupError):
            record_script(values, 'ClaudeCode')
        with self.assertRaises(SetupError):
            results.save_latest({}, self.state, values, 'ClaudeCode')
        results.save_latest({}, self.state, values, 'human-screen')
        raw = path.read_bytes()
        for invalid in ({'H01-01': 'OK'}, {'W01-12': '未確認'}, {'W01-12': 'secret@example.invalid'}, {'W01-16': dict(status='OK', reason='secret')}, dict(values, password='secret'), {}):
            with self.assertRaises(SetupError):
                record_script(invalid, 'ClaudeCode')
            with self.assertRaises(SetupError):
                results.save_latest({}, self.state, invalid, 'human-screen')
            self.assertEqual(raw, path.read_bytes())
        self.assertNotIn(b'secret', raw)
        with self.assertRaises(SetupError):
            results.save_latest({}, self.state, values, 'weekly')
        record = dict(identity=dict(catalog=auto.catalog_digest(), settings_sha256='digest'), items={key: {} for key in values})
        suite.merge_observations(self.state, record, items)
        self.assertEqual(values, {key: row['status'] for key, row in record['items'].items()})
        self.assertEqual(values, {row['id']: row['result'] for row in results.latest(self.state, items)})
        record['items']['W01-12']['status'] = 'NG'
        for field, value in [('at', time.time() + 3600), ('commit', 'b' * 40), ('action', 'PR'), ('action', 'ClaudeCode'), ('environment', dict(source, uid='other')), ('environment', dict(source, settings='old'))]:
            saved = json.loads(raw)
            for row in saved['items'].values():
                row[field] = value
            path.write_text(json.dumps(saved), encoding='utf8')
            suite.merge_observations(self.state, record, items)
            self.assertEqual('NG', record['items']['W01-12']['status'])
            self.assertEqual('未実施', record['items']['W01-16']['status'])
            self.assertTrue(all(row['result'] == '未実施' for row in results.latest(self.state, items)))

    ##################################################################################################################################################
    # test_windows_evidenceメソッド
    # 同じ版のWindowsの検査に限り結果を取り込む。
    ##################################################################################################################################################
    def test_windows_evidence(self):
        from security import review_checks
        sha = 'a' * 40
        run = dict(head_sha=sha, event='push', head_branch='main', id=10, status='completed', conclusion='success')
        job = dict(head_sha=sha, name='validate', conclusion='success')
        for row, jobs, expected in [(run, [job], True), (dict(run, conclusion='failure'), [], False), (run, [], None), (run, [dict(job, head_sha='b' * 40)], None), (dict(run, status='queued'), [job], None)]:
            with patch.object(review_checks, 'github', side_effect=[dict(sha=sha), dict(workflow_runs=[row]), dict(total_count=len(jobs), jobs=jobs)]):
                self.assertIs(expected, review_checks.windows_result({}))


if __name__=='__main__':
    unittest.main()
