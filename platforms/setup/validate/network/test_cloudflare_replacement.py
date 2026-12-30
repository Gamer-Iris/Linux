######################################################################################################################################################
# ファイル   : test_cloudflare_replacement.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import base64
import contextlib
import copy
import io
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import apps
from network import cloudflare_initial as cf
from security.ssh_keys import SetupError
from validate.crosscutting.test_validate_settings import valid_settings


######################################################################################################################################################
# CloudflareReplacementTestsクラス
# 対象DNSだけの置換と、対話承認・退避・再実行の条件を確認する。
######################################################################################################################################################
class CloudflareReplacementTests(unittest.TestCase):
    ##################################################################################################################################################
    # fixtureメソッド
    # 既存DNSとTunnelの状態を用意し、API・対話・公開停止確認を置き換える。
    ##################################################################################################################################################
    def fixture(self, stack, folder):
        from network.homepage_public import settings as public_settings
        settings = public_settings(valid_settings())
        settings['cloudflare']['hostnames'] = {key:key.replace(chr(95), chr(45)) + '.example.invalid' for key in settings['cloudflare']['hostnames']}
        owner = {'aud':'c' * 64, 'team_domain':'fixture.cloudflareaccess.com', 'protected':list(settings['cloudflare']['hostnames'].values())}
        settings['cloudflare']['verified_access'] = owner
        item = settings['cloudflare']
        zone = {'id': item.pop('zone_id'), 'name': 'example.invalid', 'account': {'id': item.pop('account_id')}, 'status': 'active'}
        tunnel = item.pop('tunnel_id')
        item['hostnames']['homepage'] = 'example.invalid'
        self.zones = [zone]
        self.config = {'ingress': [{'hostname': 'old.example.invalid', 'service': 'http://old.invalid'}]}
        self.records = {name: [{'id': format(i, '032x'), 'type': 'A', 'name': name, 'content': '192.0.2.7'}] for i, name in enumerate(item['hostnames'].values(), 1)}
        self.records['untouched.example.invalid'] = [{'id': 'f'*32, 'type': 'TXT', 'content': 'synthetic'}]
        self.writes = []
        self.fail_method = None
        self.connected = False

        ##############################################################################################################################################
        # api 関数
        # 照会・一括更新・失敗注入を模擬し、APIへの変更要求を記録する。
        ##############################################################################################################################################
        def api(_settings, path, method='GET', data=None):
            if method != 'GET':
                self.writes.append((path, method))
                if method == self.fail_method:
                    self.fail_method = None
                    raise SetupError('synthetic interruption')
                if path.endswith('/batch'):
                    revised = copy.deepcopy(self.records)
                    for name, rows in revised.items():
                        revised[name] = [r for r in rows if r['id'] not in {x['id'] for x in data['deletes']}]
                    for record in data['puts']:
                        revised[record['name']] = [r for r in revised[record['name']] if r['id'] != record['id']] + [copy.deepcopy(record)]
                    self.records = revised
                elif method == 'PUT' and '/dns_records/' in path:
                    identity = path.rsplit('/', 1)[1]
                    self.records[data['name']] = [r for r in self.records[data['name']] if r['id'] != identity] + [dict(data, id=identity)]
                elif method == 'PUT':
                    self.config = copy.deepcopy(data['config'])
                elif method == 'DELETE':
                    for name, rows in self.records.items():
                        self.records[name] = [r for r in rows if r['id'] != path.rsplit('/', 1)[1]]
                elif method == 'POST':
                    self.records.setdefault(data['name'], []).append(dict(data, id='e'*32))
                return {}
            if path.startswith('/zones?'):
                name = parse_qs(urlsplit(path).query)['name'][0]
                return [z for z in self.zones if z['name'] == name]
            if '/dns_records?' in path:
                name = parse_qs(urlsplit(path).query)['name'][0]
                return copy.deepcopy(self.records.get(name, []))
            if path.endswith('/connections'):
                return [{}] if self.connected else []
            if path.endswith('/configurations'):
                return {'config': copy.deepcopy(self.config)}
            if path.startswith('/zones/'):
                return zone
            return {'id': tunnel, 'config_src': 'cloudflare'}
        stack.enter_context(patch.object(cf, 'public_settings', side_effect=copy.deepcopy))
        stack.enter_context(patch.object(cf.cloudflare_access, 'prepare', return_value=owner))
        stack.enter_context(patch.object(cf.cloudflare_access, 'verify'))
        stack.enter_context(patch.object(cf.cloudflare_access, 'finish'))
        stack.enter_context(patch.object(cf, 'api', side_effect=api))
        stack.enter_context(patch.object(cf.sys.stdin, 'isatty', return_value=True))
        stack.enter_context(patch('builtins.input', return_value='REPLACE'))
        stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
        stack.enter_context(patch.object(apps, 'publication_closed'))
        stack.enter_context(patch.object(apps, 'resource', return_value={'data': {'CLOUDFLARE_TOKEN': base64.b64encode(settings['app_secrets']['cloudflare']['token'].encode()).decode()}}))
        return settings, Path(folder)

    ##################################################################################################################################################
    # test_apex_and_derived_identifiers_replace_only_selected_objects_and_resumeメソッド
    # 識別子を解決して対象だけを置換し、中断後も初回退避を保ち、再実行は冪等にする。
    ##################################################################################################################################################
    def test_apex_and_derived_identifiers_replace_only_selected_objects_and_resume(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
            settings, state = self.fixture(stack, tmp)
            self.assertEqual([], cf.validate(settings))
            self.config = cf.desired(settings)
            self.fail_method = 'PUT'
            with self.assertRaises(SetupError):
                cf.prepare(settings, interactive=True, state=state)
            backup = next(state.glob('cloudflare-before-*.json'))
            before = backup.read_bytes()
            if os.name != 'nt':
                self.assertEqual(0o600, backup.stat().st_mode & 0o777)
            cf.prepare(settings, interactive=True, state=state)
            self.assertEqual(before, backup.read_bytes())
            self.assertEqual('TXT', self.records['untouched.example.invalid'][0]['type'])
            count = len(self.writes)
            cf.prepare(settings, state=state)
            self.assertEqual(count, len(self.writes))
            self.assertEqual(cf.desired(settings), self.config)
            self.assertNotIn('zone_id', settings['cloudflare'])

    ##################################################################################################################################################
    # test_mail_records_survive_update_batch_failure_and_retryメソッド
    # 住所レコードの置換失敗と再試行でもMX・TXT・CAAを保ち、重複CNAMEを作らない。
    ##################################################################################################################################################
    def test_mail_records_survive_update_batch_failure_and_retry(self):
        for multiple in (False, True):
            with self.subTest(multiple=multiple), tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
                settings, state = self.fixture(stack, tmp)
                self.config = cf.desired(settings)
                name = settings['cloudflare']['hostnames']['homepage']
                keep = [dict(id=c*32, type=t, name=name, content='synthetic') for c,t in zip('abc', ('MX','TXT','CAA'))]
                self.records[name].extend(copy.deepcopy(keep))
                if multiple: self.records[name].append(dict(id='d'*32, type='AAAA', name=name, content='::1'))
                before = copy.deepcopy(self.records[name])
                self.fail_method = 'POST' if multiple else 'PUT'
                with self.assertRaises(SetupError): cf.prepare(settings, interactive=True, state=state)
                self.assertEqual(before, self.records[name])
                cf.prepare(settings, interactive=True, state=state)
                self.assertEqual(keep, [r for r in self.records[name] if r['type'] not in ('A','AAAA','CNAME')])
                self.assertEqual(1, sum(r['type']=='CNAME' for r in self.records[name]))
                self.assertFalse(any(method=='DELETE' for _,method in self.writes))
                before = len(self.writes)
                cf.prepare(settings, state=state)
                self.assertEqual(before, len(self.writes))

    ##################################################################################################################################################
    # test_delegated_name_stops_before_any_writeメソッド
    # NSで委任された名前は変更を一件も行わず拒否することを確かめる。
    ##################################################################################################################################################
    def test_delegated_name_stops_before_any_write(self):
        with tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
            settings, state = self.fixture(stack, tmp)
            name = settings['cloudflare']['hostnames']['navidrome']
            self.records[name].append(dict(id='a'*32, type='NS', name=name, content='synthetic'))
            with self.assertRaises(SetupError): cf.prepare(settings, interactive=True, state=state)
            self.assertEqual([], self.writes)

    ##################################################################################################################################################
    # test_no_confirmation_connected_or_ambiguous_zone_never_writesメソッド
    # 承認なし・接続中・所有者違い・zoneの曖昧さを変更前に拒否する。
    ##################################################################################################################################################
    def test_no_confirmation_connected_or_ambiguous_zone_never_writes(self):
        for problem in ('yes', 'connected', 'account', 'multiple', 'zone'):
            with self.subTest(problem=problem), tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
                settings, state = self.fixture(stack, tmp)
                if problem == 'connected': self.connected = True
                if problem == 'account': self.zones[0]['account']['id'] = 'b'*32
                if problem == 'multiple': self.zones.append(dict(self.zones[0], id='c'*32))
                if problem == 'zone': self.zones.append(dict(self.zones[0], id='c'*32, name=settings['cloudflare']['hostnames']['bluemap1']))
                with self.assertRaises(SetupError):
                    cf.prepare(settings, interactive=problem != 'yes', state=state)
                self.assertEqual([], self.writes)

    ##################################################################################################################################################
    # test_backup_failure_and_foreign_dns_result_stop_before_mutationメソッド
    # 退避失敗や別名DNSの応答では変更APIを呼ばないことを確かめる。
    ##################################################################################################################################################
    def test_backup_failure_and_foreign_dns_result_stop_before_mutation(self):
        for problem in ('backup', 'dns'):
            with self.subTest(problem=problem), tempfile.TemporaryDirectory() as tmp, contextlib.ExitStack() as stack:
                settings, state = self.fixture(stack, tmp)
                if problem == 'backup': stack.enter_context(patch.object(cf, 'private_write', side_effect=SetupError('synthetic disk failure')))
                else: self.records['example.invalid'][0]['name'] = 'other.invalid'
                with self.assertRaises(SetupError):
                    cf.prepare(settings, interactive=True, state=state)
                self.assertEqual([], self.writes)


if __name__ == '__main__':
    unittest.main()
