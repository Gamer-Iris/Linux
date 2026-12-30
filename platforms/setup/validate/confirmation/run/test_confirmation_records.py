######################################################################################################################################################
# ファイル   : test_confirmation_records.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import hashlib
import tempfile
import unittest
from unittest.mock import patch, Mock
from pathlib import Path

from confirmation.run import confirmation_records as records
from confirmation.run import confirmation_criteria as criteria
from confirmation.run import confirmation_readonly as read

BOOT = hashlib.sha256(b'new').hexdigest()


######################################################################################################################################################
# sample 関数
# 複数の検体を区別する。
######################################################################################################################################################
def sample(handle='disk'):
    return {'claim': dict(uid='uid', handle=handle, path='Li9h', sha256='a' * 64)}


######################################################################################################################################################
# evidence 関数
# 三機の実測を模した再起動記録を作る。
######################################################################################################################################################
def evidence(session):
    opening = None if session == 'closed' else dict(session=session, boot='new', opened=21)
    watches = {name: [dict(at=t, boot='new', muted=True, failures=[]) for t in (9, 17)] for name in records.WORKERS}
    inspection = dict(api=True, ready=list(records.HOSTS), session=session, watches=watches, openings=dict.fromkeys(records.WORKERS, opening), onboot=1)
    return dict(started=10, healthy_at=20, inspection=inspection)


######################################################################################################################################################
# details 関数
# 移動・復元で実測する明細を補う。
######################################################################################################################################################
def details(number):
    facts = dict(criteria.EXPECTED[number])
    if number == 'H07-03':
        facts['hosts'] = {h: dict(owner=p, qemu=1, tasks=[h], reason='confirmed', notice_id=h, notice=i*6+1, approved=i*6+2, start=i*6+3, recovered=i*6+4, healthy=i*6+5) for i, (h, p) in enumerate(zip(records.HOSTS, criteria.NODES))}
    if number == 'H08-01':
        row = dict(total=100, worker=25, extra_ram=20, peak=5, free=70, extra=5, cores=12, busy=3, extra_cpu=3, read_ms=50, write_ms=60)
        facts.update(candidates={'pve-02': row, 'pve-03': dict(row, busy=12)}, selected='pve-02')
    if number in ('H08-03', 'H08-04'):
        facts.update(selected='pve-02', owners=['pve-02'])
    if number in ('R04-03', 'R04-04', 'B09-01', 'R08-03'):
        facts.update(claims=['pvc'], verified_claims=['pvc'])
    if number.startswith('R04'):
        facts.update(old_uid='old', new_uid='uid', source='gen', verified_source='gen')
    if number == 'R08-01':
        facts.update(length=5, expected_length=5, sha256='a' * 64, expected_sha256='a' * 64)
    if number == 'R08-03':
        facts.update(revision=1000000090, prior_max=90)
    return facts


######################################################################################################################################################
# EvidenceTestsクラス
# 作業の対象、実測と時期を照合する。
######################################################################################################################################################
class EvidenceTests(unittest.TestCase):
    ##################################################################################################################################################
    # setUpメソッド
    # 管理機の状態領域を分離する。
    ##################################################################################################################################################
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.state = Path(folder.name).resolve()
        (self.state / 'cluster-uid').write_text('uid')

    ##################################################################################################################################################
    # test_collectionメソッド
    # 別機、古い記録、別の環境、再送を区別する。
    ##################################################################################################################################################
    def test_collection(self):
        import time
        from confirmation.run import confirmation_capture as capture
        number = 'H08-01'
        node = 'pve-02'
        row = dict(number=number, machine=node, uid='uid', sequence='abc', facts=details(number), at=time.time())
        for changed in (dict(machine='pve-03'), dict(uid='old'), dict(at=time.time()-records.TTL-1), dict(at=time.time()+100)):
            capture.ingest({}, self.state, node, [dict(row, **changed)])
            self.assertIsNone(records.read({}, self.state, number))
        capture.ingest({}, self.state, node, [row])
        self.assertTrue(records.read({}, self.state, number))
        capture.ingest({}, self.state, node, [dict(row, facts={})])
        self.assertTrue(records.read({}, self.state, number))
        with patch.object(records, 'begin', side_effect=OSError()):
            self.assertIsNone(capture.start({}, self.state, number))
        ticket = capture.start({}, self.state, number)
        with patch.object(records, 'finish', side_effect=OSError()):
            capture.finish({}, self.state, ticket, row['facts'])
        self.assertIsNone(records.read({}, self.state, number))

    ##################################################################################################################################################
    # test_operationsメソッド
    # 項目ごとに成立、違反、欠測を分ける。
    ##################################################################################################################################################
    def test_operations(self):
        from confirmation.run import confirmation_infrastructure as live
        from network import calico_pools as calico
        cidr = '10.244.0.0/16'
        settings = dict(kubernetes=dict(pod_network_cidr=cidr))
        hosts = {name: '192.0.2.' + str(i) for i, name in enumerate((*records.HOSTS, *criteria.NODES, 'pve-04', 'pve-05', 'pve-06'), 1)}
        ledger = {key: dict(origin='https://' + hosts['pve-01']) for key in (*live.ORIGINS, *map(str, range(10)))}
        self.enterContext(patch.object(live, 'addresses', return_value=hosts))
        self.enterContext(patch('network.homepage_public.load', return_value=dict(routes=ledger)))
        pools = [dict(metadata=dict(name=k, uid=k), spec=v) for k, v in calico.pools(cidr).items()]
        for number in criteria.EXPECTED:
            with self.subTest(number=number):
                ticket = records.begin(settings, self.state, number, 'run', 'gen')
                facts = details(number)
                if number == 'R09-03':
                    now = ticket['started']
                    facts = dict(ordinary_closures=2, requested=now-3, game_end=now-2, tunnel_end=now-1)
                if number.startswith('K06'):
                    facts.update(pools=pools, initial=pools, podSubnet=cidr, clusterCIDR=cidr)
                if number.startswith('K07'):
                    address = hosts['ubuntu-101']
                    row = dict(entries=1, addresses=[address], reapplied=[address], https=[200, 200], verified=True)
                    facts.update(advertise=address, hosts=dict.fromkeys(records.HOSTS, row))
                if number == 'S08-01':
                    facts.update(workers=list(records.WORKERS), allowed={k: ledger[k]['origin'] for k in live.ORIGINS})
                if number == 'S08-05':
                    facts.update(probe_ttl=900, policy=calico.POLICY, probe_uid=['a', 'b'], image_match=True)
                if number == 'S08-04':
                    facts.update(owner_uid='a', expected_owner='a', pod_ip='10.244.128.1')
                    facts['routes'] = {k: dict(origin=ledger[k]['origin'], http=200, screen=k, certificate=True, websocket=101 if k == 'truenas' else 401) for k in live.ORIGINS}
                if number in ('S02-06', 'S08-02', 'S08-06'):
                    denied = sorted(set(hosts) | {'proxy', 'server1', 'server2', 'database'})
                    facts['placements'] = {}
                    for worker in records.WORKERS:
                        group = {}
                        for role in ('probe', 'cloudflare', 'homepage-information'):
                            uid = worker + role
                            group[role] = dict(
                                uid=uid, expected_uid=uid, owner_uid=role, expected_owner=role, ip='10.244.128.2',
                                listening=denied, denied=denied, public=list(ledger), responses=list(live.ORIGINS),
                                received={k: hosts[worker] for k in live.ORIGINS if k != 'truenas'},
                                translations={k: [hosts[worker]] for k in live.ORIGINS}
                            )
                        facts['placements'][worker] = group
                key = next(iter(facts))
                for expected in (True, False, None):
                    records.finish(settings, self.state, ticket, facts)
                    if number == 'R09-03':
                        import time
                        checks = dict.fromkeys('W09-02 W09-03 W07-01 W07-02 W07-03 W07-04'.split(), 'OK')
                        first = dict(run='first', deadline=now+90)
                        second = dict(run=ticket['run'], deadline=now+60)
                        proof = dict(first=first, second=second, deadline=now+60, stopped=time.time(), closed=time.time(), initial=checks, final=checks, guards=True, tunnel=True)
                        records.save(*records.storage(self.state), 'publication.json', proof)
                    self.assertIs(records.read(settings, self.state, number), expected)
                    if expected is True:
                        facts[key] = 'different'
                    elif expected is False:
                        del facts[key]

    ##################################################################################################################################################
    # test_integrityメソッド
    # 別の作業・世代・設定・対象・時期と改変を退ける。
    ##################################################################################################################################################
    def test_integrity(self):
        number = 'H07-03'
        ticket = records.begin({}, self.state, number, 'run', 'gen')
        facts = details(number)
        records.finish({}, self.state, ticket, facts)
        self.assertTrue(records.read({}, self.state, number, ticket))
        for key in ('phase', 'generation', 'run', 'target', 'cluster', 'source'):
            self.assertIsNone(records.read({}, self.state, number, {**ticket, key: 'mock'}))
        self.assertIsNone(records.read({'new': True}, self.state, number))
        folder, secret = records.storage(self.state)
        file = folder / (number + '.json')
        original = file.read_bytes()
        file.write_bytes(original.replace(b'ready', b'other'))
        self.assertIsNone(records.read({}, self.state, number))
        file.write_bytes(original)
        for flag in ({'mock': True}, {'source': 'mock'}, {'x': [{'simulated': True}]}):
            with self.assertRaises(ValueError):
                records.finish({}, self.state, ticket, dict(facts, **flag))
        for run, gen in (('next', 'gen'), ('run', 'other')):
            records.begin({}, self.state, number, run, gen)
            self.assertIsNone(records.read({}, self.state, number))
            with self.assertRaises(ValueError):
                records.finish({}, self.state, ticket, facts)

    ##################################################################################################################################################
    # test_rebootメソッド
    # 検体の差、欠測と公開の早すぎる復帰を区別する。
    ##################################################################################################################################################
    def test_reboot(self):
        self.assertIsNone(read.same_samples({}, {}))
        self.assertFalse(read.same_samples(sample(), sample('new')))
        worker = records.WORKERS[0]
        data = dict(evidence('open'), healthy_boots={worker: BOOT})
        self.assertTrue(read.reboot_result(data, worker, 'open'))
        data['inspection']['openings'][worker]['opened'] = 19
        self.assertFalse(read.reboot_result(data, worker, 'open'))
        data['inspection']['watches'][worker].pop()
        self.assertIsNone(read.reboot_result(data, worker, 'open'))

    ##################################################################################################################################################
    # test_timerメソッド
    # 予約の実行と期限、3台の実効値を区別する。
    ##################################################################################################################################################
    def test_timer(self):
        import json
        from confirmation.external import confirmation_external as external
        from core import operations_runtime
        first = dict(run='a' * 32, deadline=100, cluster_uid='uid')
        second = dict(first, run='b' * 32)
        self.assertEqual('未確認', external.timer_result(None, second))
        self.assertEqual('NG', external.timer_result(first, dict(second, deadline=101)))
        self.assertEqual('NG', external.timer_result(first, first))
        self.assertEqual('OK', external.timer_result(first, second))
        (self.state / 'publication-test.json').write_text(json.dumps(first))
        timer = json.dumps([dict(unit='linux-publication-test.timer', next=100000000)])
        values = [timer + ' Temporary publication closure ' + first['run']]
        values.extend(timer + json.dumps(dict(first, worker=w)) for w in records.WORKERS)
        with patch.object(operations_runtime, 'Remote') as remote:
            remote.return_value.run.side_effect = [Mock(stdout=value.encode()) for value in values]
            self.assertEqual(first, external.effective_timer({}, self.state))
            remote.return_value.run.side_effect = [Mock(stdout=values[0].replace('100000000', '99000000').encode())]
            self.assertEqual({'invalid': True}, external.effective_timer({}, self.state))

    ##################################################################################################################################################
    # test_sealedメソッド
    # 隔離APIと復号鍵の指紋・復号対象を独立に検証する。
    ##################################################################################################################################################
    def test_sealed(self):
        from confirmation.recovery import confirmation_operations as op
        from backup.backup_operations import fingerprints, secret_summary
        keys = fingerprints([{'data': {'tls.key': 'YWJj'}}])
        self.assertEqual([hashlib.sha256(b'abc').hexdigest()], keys)
        expected = {name: secret_summary({'data': name}) for name in ('minecraft', 'homepage')}
        backup = dict(cluster_uid='uid', volumes=[], database=dict(catalogue={}), sealed_expected=expected, sealed_fingerprints=keys, etcd=dict(snapshot=dict(revision=1)))
        proof = dict(cluster_uid='uid', sealed=dict(secrets=expected, fingerprints=keys), etcd='etcd-check', revision=1000000001)
        self.assertEqual({'B04-05': True}, op.restore_checks(backup, proof))
        proof['isolated_api'] = dict(pool_count=2, pools_match=True, secret_decrypted=True)
        proof['sealed']['fingerprints'] = ['a' * 64]
        self.assertEqual({'B04-04': True, 'B04-05': False}, op.restore_checks(backup, proof))
        proof['sealed'] = dict(secrets=dict(expected, homepage=expected['minecraft']), fingerprints=keys)
        self.assertFalse(op.restore_checks(backup, proof)['B04-05'])

    ##################################################################################################################################################
    # test_loadメソッド
    # 1分窓のp95と欠測を判定する。
    ##################################################################################################################################################
    def test_load(self):
        from confirmation.game import trial_watch as watch
        row = dict(api_ms=1, game_ms=1, osd_ms=1)
        for name in (*watch.VM, watch.HOST):
            row.update({name + suffix: 1 for suffix in ('.cpu_wait_pct', '.memory_pct', '.probe_ms')})
        baseline = [row] * 6
        self.assertIsNone(watch.percentiles(baseline, [row] * 5))
        self.assertIsNone(watch.percentiles(baseline, [row] * 5 + [{}]))
        answer = watch.percentiles(baseline, [row] * 6 + [dict(row, api_ms=3)])
        self.assertEqual(dict(baseline=1, peak=3, ratio=3, windows=2), answer['api_ms'])

    ##################################################################################################################################################
    # test_endpointメソッド
    # 作業の実測と模擬検査を独立させ、他の機器の値を流用しない。
    ##################################################################################################################################################
    def test_endpoint(self):
        from confirmation.run import confirmation_infrastructure as live
        number = 'K07-01'
        facts = details(number)
        address = '192.0.2.1'
        facts['hosts'] = {name: dict(entries=1, addresses=[address], reapplied=[address]) for name in records.HOSTS}
        ticket = records.begin({}, self.state, number, 'abc', 'def')
        from bootstrap import api_endpoint as endpoint
        with patch.object(endpoint, 'boot_identifier', return_value='boot'), patch.object(endpoint, 'transactions', side_effect=[10, 10, 10, 11]), patch.object(endpoint, 'resolve', return_value=[address]):
            for queries in (0, 1):
                data = endpoint.sample(address, '127.0.0.1 localhost', '127.0.0.1 localhost\n' + address + ' ' + endpoint.NAME)
                self.assertEqual([0, 0, queries], [data[k] for k in ('conflict_writes', 'other_changes', 'dns_queries')])
        with patch.object(live, 'addresses', return_value={'ubuntu-101': address}):
            records.finish({}, self.state, ticket, facts)
            self.assertTrue(records.read({}, self.state, number))
            facts['hosts']['ubuntu-201']['entries'] = 2
            records.finish({}, self.state, ticket, facts)
            self.assertFalse(records.read({}, self.state, number))
            del facts['hosts']['ubuntu-201']
            records.finish({}, self.state, ticket, facts)
            self.assertIsNone(records.read({}, self.state, number))

    ##################################################################################################################################################
    # test_externalメソッド
    # ブラウザでの表示とHTMLの受信を区別し、IPv6は無応答を拒否とみなさない。
    ##################################################################################################################################################
    def test_external(self):
        from confirmation.external import confirmation_external_worker as worker
        with patch.object(worker.urllib.request, 'build_opener') as opener, patch.object(worker, 'rendered') as draw:
            page = opener.return_value.open.return_value.__enter__.return_value
            page.status = 200
            page.read.return_value = b'<title>Navidrome</title><script></script>'
            for status in ('open', 'closed', 'unknown'):
                draw.return_value = status
                self.assertEqual(status, worker.content({}, 'W07-04', 'https://example.invalid/app/'))
        with patch.object(worker.socket, 'socket') as stream:
            channel = stream.return_value.__enter__.return_value
            for error, expected in [(TimeoutError(), 'unknown'), (ConnectionRefusedError(), 'closed')]:
                channel.recv.side_effect = error
                self.assertEqual(expected, worker.udp('::1', 1, worker.socket.AF_INET6))

    ##################################################################################################################################################
    # test_rotationメソッド
    # 変更対象の認証結果を同じ作業に限定する。
    ##################################################################################################################################################
    def test_rotation(self):
        from confirmation.recovery.confirmation_operations import rotation
        plan = dict(run='run')
        folder, key = records.storage(self.state, True)
        for value in (True, False, None):
            records.save(folder, key, 'rotation.json', dict(plan=records.digest(plan), checks={'db': value}))
            self.assertIs(value, rotation(self.state, plan))
            self.assertIsNone(rotation(self.state, dict(run='other')))

    ##################################################################################################################################################
    # test_publicationメソッド
    # 再起動後に同じ本公開と閉鎖だけを認め、早い復帰・失効・一時公開を退ける。
    ##################################################################################################################################################
    def test_publication(self):
        session = 'a' * 32
        for host in records.HOSTS:
            before = dict(published=session, boots={host: 'before'}, music='same')
            after = dict(published=session, boots={host: BOOT}, routes={}, music='same')
            detail = dict(evidence(session), before_boots=before['boots'], healthy_boots=after['boots'])
            number = 'H05-0' + str(records.HOSTS.index(host) + 1)
            for current in (session, 'b' * 32, 'closed', None, 'timed', 'isolated', 'moved', 'restored'):
                after['published'] = current
                self.assertEqual(current == session, read.compare(before, after, [host], {host: detail})[number])
            detail['inspection']['openings']['ubuntu-301']['opened'] = 15
            self.assertFalse(read.reboot_result(detail, host, session))
            detail.update(evidence('closed'))
            self.assertTrue(read.reboot_result(detail, host, 'closed'))

    ##################################################################################################################################################
    # test_pvcメソッド
    # 逐次読み取りで同じ検体を指定し、失敗時にも作業Podを解放する。
    ##################################################################################################################################################
    def test_pvc(self):
        from backup import backup_volumes as volumes
        claims = [dict(name=name, uid=name, handle=name, key=name, namespace='minecraft') for name in ('a', 'b')]
        pair = Mock(stdout=b'Li9h ' + b'a' * 64 + b'  -')
        with patch.object(volumes, 'inventory', return_value=claims), patch.object(volumes, 'pod') as pod, patch.object(volumes, 'kubectl', return_value=pair) as run, patch.object(volumes, 'check_identity'), patch.object(volumes, 'release_readonly') as release:
            first = read.pvc_samples({})
            self.assertEqual(set(first), {'a', 'b'})
            self.assertEqual(read.pvc_samples({}, first), first)
            self.assertEqual(run.call_args.args[-1], 'Li9h')
            self.assertIs(pod.call_args.kwargs['writable'], False)
            run.side_effect = OSError()
            self.assertIsNone(read.pvc_samples({}, first))
            self.assertEqual(release.call_count, 5)

    ##################################################################################################################################################
    # test_bindingメソッド
    # 入口の取り違え、期限切れ、別環境、署名付きの模擬記録を退ける。
    ##################################################################################################################################################
    def test_binding(self):
        from confirmation.run.confirmation_evidence import READERS
        number = 'H07-03'
        ticket = records.begin({}, self.state, number, 'abc', 'def')
        facts = details(number)
        records.finish({}, self.state, ticket, facts)
        self.assertIs(READERS['controller']({}, self.state, [number])[number], True)
        self.assertIsNone(READERS['recovery']({}, self.state, [number])[number])
        with patch.object(records.time, 'time', return_value=ticket['started'] + records.TTL + 5):
            self.assertIsNone(records.read({}, self.state, number))
        folder, secret = records.storage(self.state)
        proof = records.load(folder, secret, number + '.json')
        for change in ({'mock': True}, {'run': 'other'}, {'source': 'scenario'}, {'generation': 'old'}):
            records.save(folder, secret, number + '.json', dict(proof, facts=dict(facts, **change)))
            self.assertIsNone(records.read({}, self.state, number))
        records.save(folder, secret, number + '.json', proof)
        (self.state / 'cluster-uid').write_text('new')
        self.assertIsNone(records.read({}, self.state, number))

    ##################################################################################################################################################
    # test_poolsメソッド
    # 再適用の差、時系列、対象違いとAPI再読の欠測を検出する。
    ##################################################################################################################################################
    def test_pools(self):
        import sys
        from confirmation.run import confirmation_infrastructure as live
        from confirmation.run.confirmation_evidence import READERS
        number = 'K06-01'
        cidr = '192.0.0.0/16'
        settings = {'kubernetes': {'pod_network_cidr': cidr}}
        ticket = records.begin(settings, self.state, number, 'abc', 'def')
        pools = [dict(metadata=dict(name=name, uid=name), spec=dict(cidr=name)) for name in ('normal', 'private')]
        config = dict(pools=pools, podSubnet=cidr, clusterCIDR=cidr)
        order = criteria.EXPECTED[number]['events']
        self.assertIsNone(records.read(settings, self.state, number))
        check = Mock()
        with patch.dict(sys.modules, {'network.calico_pools': Mock(check=check)}), patch.object(live, 'pool_config', return_value=config):
            live.installed(settings, self.state, ticket, pools, order)
            self.assertTrue(READERS['pools'](settings, self.state, [number])[number])
            check.assert_called_once_with(cidr, pools)
            live.installed(settings, self.state, ticket, pools, order[::-1])
            self.assertFalse(records.read(settings, self.state, number))
            live.installed(settings, self.state, ticket, [pools[0], dict(pools[1], spec={})], order)
            self.assertFalse(records.read(settings, self.state, number))

    ##################################################################################################################################################
    # test_measured_failuresメソッド
    # 観測した違反を欠測と分け、切替前にはDB応答を使わない。
    ##################################################################################################################################################
    def test_measured_failures(self):
        self.assertIsNone(criteria.evaluate('H07-01', {'onboot': 1}, {}))
        self.assertFalse(criteria.evaluate('H07-01', {'onboot': 0}, {}))
        self.assertFalse(criteria.evaluate('S02-06', {'violation': True}, {}))
        self.assertIsNone(criteria.evaluate('R08-01', dict(length=4), {}))
        self.assertFalse(criteria.evaluate('R08-01', dict(length=4, expected_length=5), {}))
        row = details('R08-03')
        self.assertTrue(criteria.evaluate('R08-03', dict(row, revision=1000000091), {}))
        self.assertFalse(criteria.evaluate('R08-03', dict(row, revision=1000000089, api=None), {}))
        self.assertNotIn('db', criteria.EXPECTED['R08-03'])
        self.assertFalse(criteria.evaluate('R08-04', dict(db=False), {}))
        self.assertIsNone(criteria.evaluate('B09-02', dict(notice=None), {}))
        self.assertFalse(criteria.evaluate('B09-02', dict(notice='failed'), {}))

    ##################################################################################################################################################
    # test_cut_historyメソッド
    # 禁止印と切断を同じ実行に限り、別の構成と回収漏れを退ける。
    ##################################################################################################################################################
    def test_cut_history(self):
        import json
        import time
        from confirmation.run import confirmation_capture as capture
        now = time.time()
        counter = self.state / 'confirmation-automatic.json'
        counter.write_text(json.dumps(dict(last_weekly=now - 60)))
        remote = Mock()
        sample = dict(trial=1, checks=['a', 'b'])
        remote.run.side_effect = lambda name, *args, **kwargs: Mock(stdout=json.dumps(sample).encode() if name == 'pve-01' else b'0')
        with patch.object(time, 'time', return_value=now - 30):
            capture.isolation({}, self.state, remote, [])
        sample['trial'] = 0
        facts = dict(details('R09-01'), marked_at=now - 20, first_cut=now - 19, final_cut=now - 18, auto_start=0)
        for field in ('protected_changes', 'permits'):
            del facts[field]
        host = 'pve-01'
        rows = [(host, dict(machine=host, uid='', number='R09-01', facts=facts, sequence='test', at=now - 10))]
        capture.isolation({}, self.state, remote, rows)
        self.assertEqual(len(rows), 2)
        for node, row in rows:
            capture.ingest({}, self.state, node, [row])
            self.assertTrue(records.read({}, self.state, row['number']))
        self.assertFalse(criteria.evaluate('R09-01', dict(facts, protected_changes=1), {}))
        self.assertFalse(criteria.evaluate('R07-01', dict(rows[1][1]['facts'], running904=1), {}))
        self.assertIsNone(criteria.evaluate('R07-01', dict(rows[1][1]['facts'], sequence_ok=None), {}))

    ##################################################################################################################################################
    # test_log_matchesメソッド
    # 復号の照合値は引数にも環境にも渡さず、欠測と一致を分ける。
    ##################################################################################################################################################
    def test_log_matches(self):
        from backup import offline_recovery as offline
        files = {'sealed-keys': Mock(), 'encryption-config': Mock()}
        files['sealed-keys'].read_bytes.return_value = b'{"items":[{"data":{"tls.key":"YWJj"}}]}'
        files['encryption-config'].read_bytes.return_value = b'{"resources":[]}'
        with patch.object(offline.subprocess, 'run') as run, patch.object(Path, 'iterdir', return_value=[]):
            for data, expected in [(b'abcd test', 2), (b'normal', 0), (b'', None)]:
                run.return_value.stdout = data
                self.assertEqual(offline.log_matches(123, b'test\n', files, {}), expected)
                self.assertNotIn('test', str(run.call_args))
                self.assertNotIn('abc', str(run.call_args))

    ##################################################################################################################################################
    # test_degraded_proofメソッド
    # 縮退世代と全量退避の完了印を分離し、別の目録を拒否する。
    ##################################################################################################################################################
    def test_degraded_proof(self):
        import json
        from backup import backup_operations as backup
        number = 'B09-01'
        run = '20270103T030405Z-abcdef12'
        ticket = records.begin({}, self.state, number, run, 'uid')
        plan = dict(run=run, cluster_uid='uid', full=False, backup_complete=True, database={}, volumes=[dict(key='pvc', content_sha256='abc')], etcd={})
        digest = hashlib.sha256(json.dumps(plan, sort_keys=True).encode()).hexdigest()
        facts = dict(details(number), backup_run=run, source_hash=digest, read_claims=['pvc'], overwritten=0)
        del facts['verified'], facts['verified_claims']
        records.finish({}, self.state, ticket, facts)
        store = Mock(degraded=True)
        store.read.return_value = b'{}'
        self.enterContext(patch.object(backup, 'open_store', return_value=store))
        self.enterContext(patch('backup.degraded.source_plan', return_value=plan))
        self.enterContext(patch.object(backup, 'Remote'))
        self.enterContext(patch.object(backup.machines, 'capacity'))
        self.enterContext(patch.object(backup, 'isolated_namespace'))
        self.enterContext(patch.object(backup.volumes, 'restore_test', return_value='test'))
        self.enterContext(patch.object(backup.database, 'restore_test', side_effect=lambda *args, evidence: evidence.update(checked=True)))
        self.enterContext(patch.object(backup.etcd, 'restore_test', return_value='etcd'))
        self.assertIsNone(records.read({}, self.state, number))
        with self.assertRaises(backup.SetupError):
            backup.verify_restore({}, self.state, run)
        backup.verify_restore({}, self.state, run, degraded_test=True)
        self.assertTrue(records.read({}, self.state, number))
        self.assertFalse((self.state / 'restore-verified.json').exists())
        plan['database'] = {'changed': True}
        with self.assertRaises(backup.SetupError):
            backup.verify_restore({}, self.state, run, degraded_test=True)

    ##################################################################################################################################################
    # test_closureメソッド
    # 最後の時限公開と同じ閉鎖の証拠だけを照合し、欠測と違反を分ける。
    ##################################################################################################################################################
    def test_closure(self):
        import time
        number = 'R09-03'
        ticket = records.begin({}, self.state, number, 'last', 'uid')
        now = ticket['started']
        facts = dict(ordinary_closures=2, requested=now-3, game_end=now-2, tunnel_end=now-1)
        records.finish({}, self.state, ticket, facts)
        folder, key = records.storage(self.state)
        checks = {'W09-02': 'OK', 'W09-03': 'OK'}
        final = dict(checks, **{'W07-0' + str(i): 'OK' for i in range(1, 5)})
        first = dict(run='first', deadline=now+90)
        second = dict(run='last', deadline=now+60)
        proof = dict(first=first, second=second, deadline=now+60, stopped=time.time(), closed=time.time(), initial=checks, final=final, guards=True, tunnel=True)
        for change, expected in [
            ({}, True), (dict(second=first), None), (dict(guards=False), False), (dict(tunnel=False), False),
            (dict(guards=None), None), (dict(deadline=now), False), (dict(final=checks), None),
            (dict(final=dict(final, **{'W09-03': 'NG'})), False), (dict(initial=dict(checks, **{'W09-02': '未確認'})), None)
        ]:
            records.save(folder, key, 'publication.json', dict(proof, **change))
            self.assertIs(records.read({}, self.state, number), expected)
        records.finish({}, self.state, ticket, details(number))
        self.assertIsNone(records.read({}, self.state, number))

    ##################################################################################################################################################
    # test_rotated_logメソッド
    # ログの交代や欠落、切り詰めは未確認にする。
    ##################################################################################################################################################
    def test_rotated_log(self):
        import os
        from contextlib import ExitStack
        from backup import offline_recovery as offline
        files = {'sealed-keys': Mock(), 'encryption-config': Mock()}
        files['sealed-keys'].read_bytes.return_value = b'{"items":[{"data":{"tls.key":"YWJj"}}]}'
        files['encryption-config'].read_bytes.return_value = b'{"resources":[]}'
        for mode, expected in [('rename', None), ('twice', None), ('append', 1), ('lost', None), ('truncate', None), ('rewrite', None), ('normal', 0)]:
            with self.subTest(mode=mode), tempfile.TemporaryDirectory() as folder, ExitStack() as stack:
                root = Path(folder)
                path = root / 'fixture.log'
                path.write_bytes(b'history')
                stack.enter_context(patch.object(offline.subprocess, 'run', return_value=Mock(stdout=b'journal')))
                stack.enter_context(patch.object(offline, 'LOGS', root))
                if os.name == 'nt':
                    import msvcrt
                    import ctypes
                    from ctypes import wintypes
                    create = ctypes.WinDLL('kernel32', use_last_error=True).CreateFileW
                    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
                    create.restype = wintypes.HANDLE
                    stack.enter_context(patch.object(os, 'O_NOFOLLOW', 0, create=True))
                    stack.enter_context(patch.object(os, 'O_NONBLOCK', 0, create=True))
                    stack.enter_context(patch.object(os, 'open', side_effect=lambda p, flags: msvcrt.open_osfhandle(create(str(p), 2147483648, 7, None, 3, 0, None), os.O_RDONLY | os.O_BINARY)))
                from types import SimpleNamespace
                original = os.fstat
                stack.enter_context(patch.object(os, 'fstat', side_effect=lambda fd: SimpleNamespace(**{key: getattr(original(fd), key) for key in ('st_dev', 'st_ino', 'st_nlink', 'st_size')}, st_mode=0o100600, st_uid=0)))
                offsets = offline.open_logs(stack)
                self.assertIsNotNone(offsets)
                if mode == 'normal':
                    with patch.object(os, 'fstat', return_value=Mock(st_uid=1, st_mode=0o100600)):
                        self.assertIsNone(offline.open_logs(stack))
                    with patch.object(os, 'open', side_effect=OSError()):
                        self.assertIsNone(offline.open_logs(stack))
                    with patch.object(Path, 'lstat', return_value=Mock(st_mode=0o120777)):
                        self.assertIsNone(offline.open_logs(stack))
                if mode == 'append':
                    with path.open('ab') as stream:
                        stream.write(b'abc')
                if mode == 'twice':
                    path.rename(root / 'fixture.log.2')
                    path.write_bytes(b'abc')
                    path.rename(root / 'fixture.log.1')
                    path.write_bytes(b'normal')
                if mode in ('rename', 'lost'):
                    with path.open('ab') as stream:
                        stream.write(b'abc')
                    path.rename(root / 'fixture.log.1')
                    if mode == 'rename':
                        path.write_bytes(b'abc')
                if mode in ('truncate', 'rewrite'):
                    path.write_bytes(b'' if mode == 'truncate' else b'different')
                key, = offsets
                stream = Mock(wraps=offsets[key][1])
                offsets[key] = (path, stream, *offsets[key][2:])
                self.assertEqual(offline.log_matches(1, b'fixture', files, offsets), expected)
                if mode in ('rename', 'twice', 'lost'):
                    stream.read.assert_not_called()


