######################################################################################################################################################
# ファイル   : confirmation_external.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""期限付き公開の中だけで専用リポジトリを使い、登録した物を片付ける。"""
import base64
import ast
import os
import json
from pathlib import Path
import time
import uuid
from datetime import datetime, timezone

from network.homepage_public import hostnames as public_hostnames
import yaml
from core.automation_runtime import command; from core.automation_runtime import private_write
from confirmation.external.confirmation_external_repository import api as repository_api; from confirmation.external.confirmation_external_repository import validate_scope; from confirmation.external.confirmation_external_repository import preflight; from confirmation.external.confirmation_external_repository import cleanup; from confirmation.external.confirmation_external_repository import JOURNAL
from security.ssh_keys import SetupError

ROOT = Path(__file__).resolve().parents[4]




HERE = Path(__file__).resolve().parents[1]


######################################################################################################################################################
# validate_access 関数
# 発行元で設定した期限を入力し、試験と清掃の時間がないキーを使わない。
######################################################################################################################################################
def validate_access(access):
    expires = datetime.fromisoformat(access['expires_at'].replace('Z', '+00:00'))
    if expires.tzinfo is None or not 1800 <= (expires - datetime.now(timezone.utc)).total_seconds() <= 604800:
        raise SetupError('専用キーの残り時間は30分以上7日以内にしてください')
    validate_scope(access)


######################################################################################################################################################
# workflow 関数
# 外部Actionと取得用checkoutを使わない一時workflowを作る。
######################################################################################################################################################
def workflow(run='confirmation'):
    source = (ROOT / 'platforms/setup/confirmation/external/confirmation_external_worker.py').read_text(encoding='utf-8')
    tail = '''
import base64, os
plan=json.loads(os.environ['TEST_TARGETS'])
try:
    result=run(plan)
    content=base64.b64encode(json.dumps(result).encode()).decode()
    body=json.dumps({'message':'test result','content':content}).encode()
    url='https://api.github.com/repos/'+os.environ['GITHUB_REPOSITORY']+'/contents/result.json'
    request=urllib.request.Request(url,data=body,method='PUT',headers={'Authorization':'Bearer '+os.environ['GH_TOKEN'],'Accept':'application/vnd.github+json'})
    with urllib.request.urlopen(request,timeout=30) as response:
        assert response.status==201
except Exception:
    print('External confirmation failed; details suppressed')
    raise SystemExit(1)
'''
    encoded = base64.b64encode((source + tail).encode()).decode()
    step = {
        'name': 'Confirm external boundary',
        'env': {'TEST_TARGETS': '${{ secrets.TEST_TARGETS }}', 'GH_TOKEN': '${{ github.token }}'},
        'run': 'python3 -c "import base64; exec(base64.b64decode(\'' + encoded + '\'))"'
    }
    job = {'runs-on': 'ubuntu-24.04', 'timeout-minutes': 8, 'steps': [step]}
    document = {
        'name': 'confirmation', 'run-name': run, 'on': {'workflow_dispatch': {}},
        'permissions': {'contents': 'write'}, 'jobs': {'probe': job}
    }
    return yaml.safe_dump(document, sort_keys=False)


######################################################################################################################################################
# api 関数
# 例外へ宛先や認証値を残さないAPI窓口。
######################################################################################################################################################
def api(path, token, method='GET', data=None):
    return repository_api(path, token, method=method, data=data)


######################################################################################################################################################
# encrypt 関数
# 既に導入済みのlibsodiumでsecretを暗号化する。
######################################################################################################################################################
def encrypt(value, public_key):
    script = 'import base64,json,sys; from nacl.public import PublicKey,SealedBox; p=json.load(sys.stdin); print(base64.b64encode(SealedBox(PublicKey(base64.b64decode(p["key"]))).encrypt(p["value"].encode())).decode())'
    return command(['/usr/bin/python3', '-c', script], data=json.dumps({'key': public_key, 'value': value}).encode()).stdout.decode().strip()


######################################################################################################################################################
# hosted_run 関数
# 専用先を照合して登録・起動・結果回収を行い、途中失敗も片付ける。
######################################################################################################################################################
def hosted_run(access, plan, state, *, deferred=None):
    saved = preflight(access, state)
    token, prefix, branch = access['token'], saved['prefix'], saved['branch']
    marker = 'confirmation:' + uuid.uuid4().hex
    plan = dict(plan, run=marker)
    journal = state / JOURNAL
    saved.update({'run': marker, 'workflow': workflow(marker)})
    private_write(journal, json.dumps(saved))
    try:
        created = api(prefix + '/contents/.github/workflows/confirmation.yml', token, 'PUT', {'message': 'confirmation', 'content': base64.b64encode(saved['workflow'].encode()).decode(), 'branch': branch})
        saved['workflow_sha'] = created['content']['sha']
        private_write(journal, json.dumps(saved))
        public = api(prefix + '/actions/secrets/public-key', token)
        api(prefix + '/actions/secrets/TEST_TARGETS', token, 'PUT', {'encrypted_value': encrypt(json.dumps(plan), public['key']), 'key_id': public['key_id']})
        api(prefix + '/actions/workflows/confirmation.yml/enable', token, 'PUT')
        api(prefix + '/actions/workflows/confirmation.yml/dispatches', token, 'POST', {'ref': branch})
        while time.time() < plan['deadline'] - 45:
            runs = api(prefix + '/actions/workflows/confirmation.yml/runs?event=workflow_dispatch', token)['workflow_runs']
            if len(runs) > 1 or any(run.get('display_title') != marker or run.get('path') != '.github/workflows/confirmation.yml' for run in runs):
                raise SetupError('外部試験が重複しています')
            if runs and runs[0]['status'] == 'completed':
                if runs[0].get('conclusion') != 'success':
                    raise SetupError('外部試験が失敗しました')
                content = api(prefix + '/contents/result.json', token)
                result = json.loads(base64.b64decode(content['content']))
                expected = set(plan['web'])
                if plan['open']:
                    expected.add('W08-03')
                if plan['open'] and plan.get('full', True):
                    expected.update(plan['private_ports'])
                    expected.update(('S03-01', 'S03-02', 'S03-03'))
                    if 'management' in plan:
                        expected.add('S02-12')
                elif not plan['open']:
                    expected.update(('W09-02', 'W09-03'))
                if result.get('run') != marker or result.get('schema') != 1 or set(result.get('checks', {})) != expected or any(value not in ('OK', 'NG', '未確認') for value in result.get('checks', {}).values()):
                    raise SetupError('外部試験の結果が一致しません')
                return result['checks']
            time.sleep(5)
        raise SetupError('外部試験が時間内に終わりませんでした')
    finally:
        if deferred is None:
            cleanup(access, state)
        else:
            deferred.callback(cleanup, access, state)


######################################################################################################################################################
# require_timed_entry 関数
# 時間指定を受け付けない公開入口では外部操作を始めない。
######################################################################################################################################################
def require_timed_entry():
    source = (ROOT / 'platforms/setup/network/publication.py').read_text(encoding='utf-8')
    found = any(
        isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == 'add_argument'
        and any(isinstance(arg, ast.Constant) and arg.value == '--test-minutes' for arg in node.args)
        for node in ast.walk(ast.parse(source))
    )
    if not found:
        raise SetupError('時間付き公開の入口がありません。外部試験は開始しません')


######################################################################################################################################################
# internal_controls 関数
# 外部で拒否を試す管理口が内部では応答することを確かめる。
######################################################################################################################################################
def internal_controls(settings, state):
    from core.operations_runtime import Remote
    import socket
    from network.publication import boundary_services
    services = boundary_services(settings)
    targets = []
    result = {}
    # 公開先の数にかかわらず、末尾の管理用5件とゲームの管理用2件を照合する。
    for number, target in zip((1, 2, 3, 4, 5, 7, 8), services[-8:-3] + services[-2:], strict=True):
        result[f'S02-{number:02}'] = web_listener(*target) if number <= 5 else listening(*target)
    result['S02-11'] = listening('mariadb-phpmyadmin', 'mariadb-phpmyadmin-mariadb-service', 3306, settings['network']['mariadb_cluster_ip'])
    result['S02-12'] = web_listener('homepage', 'homepage-information', 9002)
    for name, host in Remote(settings).hosts.items():
        targets.append(('S02-10', host['ip'], 22))
        if name.startswith('pve-'):
            targets.append(('S02-09', host['ip'], 8006))
    for number, host, port in targets:
        result.setdefault(number, True)
        try:
            with socket.create_connection((host, port), timeout=5):
                pass
        except OSError:
            result[number] = False
    return result


######################################################################################################################################################
# exercise 関数
# ユーザーの返答後だけ公開し、例外があっても閉じる。
######################################################################################################################################################
def exercise(access, plan, state, approved, *, approval=None, settings=None, controls=None):
    require_timed_entry()
    if approved is not True:
        raise SetupError('外部試験にはユーザーの返答が必要です')
    validate_access(access)
    preflight(access, state)
    deadline = time.time() + 900
    env = dict(os.environ, LINUX_EXTERNAL_APPROVAL=approval) if approval else None
    if settings is not None and controls is None:
        controls = internal_controls(settings, state)
    attempted = False
    try:
        attempted = True
        print('外部試験の時限公開を承認する場合は OPEN と入力してください。', flush=True)
        command(['bash', str(ROOT / 'platforms/setup/setup.sh'), 'publish', '--test-minutes', '15'], timeout=120, env=env)
        first = effective_timer(settings, state)
        if settings is not None and (not first or first.get('invalid')):
            return {'W09-01': 'NG' if first else '未確認'}
        if first:
            deadline = min(deadline, first['deadline'])
        from contextlib import ExitStack
        with ExitStack() as pending:
            try:
                result = measured_run(settings, access, dict(plan, deadline=deadline, open=True), state, deferred=pending)
            finally:
                attempted = False
                stop_publication(settings, state)
        required = {*plan.get('private_ports', {}), 'S02-12', 'S03-01', 'S03-02', 'S03-03'}
        if settings is not None:
            for number in required - {'S03-02', 'S03-03'}:
                ok = len(controls) == 11 and all(value is True for value in controls.values()) if number == 'S03-01' else controls.get(number) is True
                if not ok and result.get(number) != 'NG':
                    result[number] = '未確認'
        if result['W08-03'] != 'OK':
            raise SetupError('ゲームの外部到達を確認できません。転送3件と転送先IPを確認してください')
        if time.time() >= deadline - 120:
            raise SetupError('停止と再開を確認する時間が残っていません')
        unsafe = [key for key in required if result.get(key) != 'OK']
        if unsafe:
            result.update({'W08-03': '未確認', 'W09-01': 'NG' if any(result.get(key) == 'NG' for key in unsafe) else '未確認'})
        closed = measured_run(settings, access, dict(plan, deadline=deadline, open=False), state)
        result.update({key: value for key, value in closed.items() if key.startswith('W09-')})
        if not verified_closed(settings, state, closed):
            result['W09-01'] = 'NG' if 'NG' in (closed.get('W09-02'), closed.get('W09-03')) else '未確認'
            result['W08-03'] = '未確認'
            return result
        if unsafe:
            return result
        # 同じ終了時刻を守り、残り時間だけ再開する。
        remaining = int((deadline - time.time() - 120) // 60)
        if remaining < 1:
            raise SetupError('再開を確認する時間が残っていません')
        attempted = True
        print('外部試験の再開を承認する場合は OPEN と入力してください。', flush=True)
        command(['bash', str(ROOT / 'platforms/setup/setup.sh'), 'publish', '--test-minutes', str(remaining)], timeout=60, env=env)
        second = effective_timer(settings, state)
        if settings is not None and timer_result(first, second) != 'OK':
            return {'W09-01': timer_result(first, second)}
        if second:
            deadline = min(deadline, second['deadline'])
        reopened = measured_run(settings, access, dict(plan, deadline=deadline, open=True, full=False), state)
        if reopened['W08-03'] != 'OK':
            raise SetupError('再開後の外部到達を確認できません。転送3件と転送先IPを確認してください')
        for key in plan['web']:
            outcomes = {result.get(key, '未確認'), reopened.get(key, '未確認')}
            result[key] = 'NG' if 'NG' in outcomes else 'OK' if outcomes == {'OK'} else '未確認'
        states = [result[key] for key in plan['web']]
        states += [closed.get(key, '未確認') for key in ('W09-02', 'W09-03')]
        result['W08-03'] = 'NG' if 'NG' in states else 'OK' if set(states) == {'OK'} else '未確認'
        attempted = False
        stop_publication(settings, state)
        stopped_at = time.time()
        closed_plan = dict(plan, deadline=deadline, open=False, full=False)
        final_closed = measured_run(settings, access, closed_plan, state)
        verified_closed(settings, state, final_closed)
        for key in ('W09-02', 'W09-03'):
            states = {result.get(key, '未確認'), final_closed.get(key, '未確認')}
            result[key] = 'NG' if 'NG' in states else 'OK' if states == {'OK'} else '未確認'
        outcomes = {result[key] for key in ('W09-02', 'W09-03')}
        outcomes.add(timer_result(first, second))
        closed_at = time.time()
        result['W09-01'] = 'NG' if closed_at >= deadline or 'NG' in outcomes else 'OK' if outcomes == {'OK'} else '未確認'
        if settings is not None:
            from confirmation.run import confirmation_records as records
            folder, secret = records.storage(state, True)
            proof = dict(
                first=first, second=second, deadline=deadline, stopped=stopped_at, closed=closed_at, initial=closed, final=final_closed,
                guards=closed_plan.get('guards'), tunnel=closed_plan.get('tunnel')
            )
            records.save(folder, secret, 'publication.json', proof)
        return result
    finally:
        if attempted:
            stop_publication(settings, state)


######################################################################################################################################################
# validate_plan 関数
# 四つのWeb窓口と所定の管理口だけを試験対象にする。
######################################################################################################################################################
def validate_plan(plan, settings):
    expected = {
        'W07-' + str(index).zfill(2): 'https://' + public_hostnames()[name] + suffix
        for index, (name, suffix) in enumerate((('homepage', '/'), ('bluemap1', '/'), ('bluemap2', '/'), ('navidrome', '/app/')), 1)
    }
    from maintenance.optional_services import enabled
    plan['music'] = enabled(settings)['smb']
    if not plan['music']:
        if plan.get('web') == expected:
            plan['web'] = dict(expected)
            del plan['web']['W07-04']
        del expected['W07-04']
    if plan.get('web') != expected:
        raise SetupError('外部試験のWeb宛先が設定と違います')
    from network.homepage_public import MANAGEMENT
    names = public_hostnames()
    plan['management'] = {name: 'https://' + names[name] for name in MANAGEMENT}
    ports = {'S02-01': 443, 'S02-02': 9093, 'S02-03': 80, 'S02-04': 9090, 'S02-05': 80, 'S02-07': 25575, 'S02-08': 25575, 'S02-09': 8006, 'S02-10': 22, 'S02-11': 3306}
    plan['full'] = True
    if not forwards(plan):
        raise SetupError('登録した転送3件と試験計画が違います')
    if plan.get('private_ports') != ports or set(plan.get('allowed_tcp', [])) != {25565, 19132}:
        raise SetupError('外部試験のポート一覧が違います')
    import ipaddress
    if not ipaddress.IPv4Address(plan['game']).is_global or plan.get('ipv6') and not ipaddress.IPv6Address(plan['ipv6']).is_global:
        raise SetupError('外部試験には公開側の宛先が必要です')
    if any(type(port) is not int or not 1 <= port <= 65535 or port == 19132 for port in plan.get('udp_ports', [])):
        raise SetupError('UDP試験の宛先が違います')


######################################################################################################################################################
# forwards 関数
# ユーザー登録の転送一覧を公開口と突き合わせる。
######################################################################################################################################################
def forwards(plan):
    rows = plan.get('forwarded')
    return isinstance(rows, list) and sorted(rows) == ['tcp/19132', 'tcp/25565', 'udp/19132']


######################################################################################################################################################
# closed_rules 関数
# 実効規則で空の許可集合を照合し、元の宛先以外の接続追跡による例外を拒否する。
######################################################################################################################################################
def closed_rules(table):
    gates = {'game_before', 'game_after', 'game_reply', 'game_in', 'game_out'}
    sets = [r['set'] for r in table if r.get('set', {}).get('name') == 'game_open']
    if any(item.get('elem') for item in sets):
        return False
    seen = set()
    for entry in table:
        rule = entry.get('rule', {})
        if rule.get('chain') not in gates:
            continue
        seen.add(rule['chain'])
        tracked = False
        for expr in rule['expr']:
            if '"ct"' not in json.dumps(expr):
                continue
            tracked = True
            match = expr.get('match', {})
            ct = match.get('left', {}).get('ct', {})
            if ct.get('key') != 'daddr' or ct.get('dir') != 'original' or match.get('op') not in ('==', 'in'):
                return False
        if tracked and not any(expr.get('match', {}).get('right') == '@game_open' and expr['match']['op'] in ('==', 'in') for expr in rule['expr']):
            return False
    return True if len(sets) == 1 and seen == gates else None


######################################################################################################################################################
# counters 関数
# 試験用通信の到達数と遮断数だけを各機から読み取る。
######################################################################################################################################################
def counters(settings, name):
    from core.operations_runtime import Remote
    from security.node_guard import TABLE
    remote = Remote(settings)
    result = {}
    for host in remote.hosts:
        if not host.startswith('ubuntu-'):
            continue
        raw = remote.run(host, 'nft -j list table inet ' + TABLE + '\n', read_only=True)
        table = json.loads(raw.stdout)['nftables']
        rules = [row['rule'] for row in table if row.get('rule', {}).get('comment') == name]
        counts = [(rule['handle'], term['counter']['packets']) for rule in rules for term in rule['expr'] if 'counter' in term]
        if len(counts) != 1:
            raise SetupError('試験通信の計測規則を確認できません')
        result[host] = (*counts[0], closed_rules(table)) if name == 'trial-denied' else counts[0]
    from security.node_guard_control import NODES
    if set(result) != set(NODES):
        raise SetupError('試験通信の観測元が不足しています')
    return result


######################################################################################################################################################
# measured_run 関数
# 同じ試験の前後で受信記録の欠落と規則の交換を区別する。
######################################################################################################################################################
def measured_run(settings, access, plan, state, *, deferred=None):
    if settings is None or (plan['open'] and not plan.get('full', True)):
        return hosted_run(access, plan, state)
    name = 'trial-other' if plan['open'] else 'trial-denied'
    key = 'S03-02' if plan['open'] else 'W09-03'
    before = counter_sample(settings, name)
    checks = hosted_run(access, plan, state, deferred=deferred)
    if any(value == 'NG' and number.startswith(('S02-', 'S03-', 'W09-')) for number, value in checks.items()):
        if checks.get(key) == 'OK':
            checks[key] = '未確認'
        return checks
    after = counter_sample(settings, name)
    if not plan['open'] and checks.get('W09-02') != 'NG':
        closure = stopped(settings, state)
        plan['tunnel'] = True if closure == 'OK' else False if closure == 'NG' else None
        if closure != 'OK':
            checks['W09-02'] = closure
    if not plan['open']:
        gate = [row[2] if len(row) == 3 else None for sample in (before, after) if sample for row in sample.values()]
        if False in gate:
            plan['guards'] = False
            checks[key] = 'NG'
        elif None in gate and checks.get(key) != 'NG':
            checks[key] = '未確認'
    if checks.get(key) != 'NG':
        if not before or not after or before.keys() != after.keys() or any(before[h][0] != after[h][0] or after[h][1] < before[h][1] for h in before):
            checks[key] = '未確認'
        elif plan['open'] and before != after:
            checks[key] = 'NG'
        elif not plan['open']:
            from confirmation.run.confirmation_collect import game_closed
            try:
                plan['guards'] = game_closed(settings)
                if not plan['guards']:
                    checks[key] = 'NG'
                elif None in gate:
                    plan['guards'] = None
                elif all(before[h][1] == after[h][1] for h in before):
                    checks[key] = '未確認'
            except Exception:
                checks[key] = '未確認'
    if checks.get(key) == 'NG':
        return checks
    if plan['open'] and plan.get('ipv6') and checks.get('S03-03') == 'OK':
        checks['S03-03'] = registered_ipv6(settings, plan)
    if plan['open'] and not plan.get('ipv6') and checks.get('S03-03') == '未確認':
        try:
            checks['S03-03'] = no_public_ipv6(settings)
        except Exception:
            checks['S03-03'] = '未確認'
    return checks


######################################################################################################################################################
# no_public_ipv6 関数
# 公開側のIPv6を登録していない場合は各機の実効経路・アドレス・遮断規則を確認する。
######################################################################################################################################################
def no_public_ipv6(settings):
    from core.operations_runtime import Remote
    from confirmation.configuration.confirmation_boundaries import ipv6
    remote = Remote(settings)
    if not ipv6(settings):
        return 'NG'
    for name in remote.hosts:
        for query in ('address show scope global', 'route show default'):
            data = remote.run(name, 'ip -j -6 ' + query + '\n', read_only=True)
            if json.loads(data.stdout) != []:
                return '未確認'
    return 'OK' if remote.hosts else '未確認'


######################################################################################################################################################
# listening 関数
# 通信制限を緩めず、Serviceの転送先と準備済みPodの実際の待受を照合する。
######################################################################################################################################################
def listening(namespace, service, port, cluster_ip=None):
    from apps import kubectl, resource
    try:
        spec = resource('service', service, namespace)['spec']
        if cluster_ip and spec.get('clusterIP') != cluster_ip:
            return False
        binding, = [row for row in spec['ports'] if row['port'] == port and row.get('protocol', 'TCP') == 'TCP']
        subsets = resource('endpoints', service, namespace)['subsets']
        found = False
        for subset in subsets:
            target, = [row['port'] for row in subset['ports'] if row.get('name') == binding.get('name') and row.get('protocol', 'TCP') == 'TCP']
            for address in subset.get('addresses', []):
                ref = address['targetRef']
                if ref['kind'] != 'Pod' or ref['namespace'] != namespace:
                    return False
                pod = resource('pod', ref['name'], namespace)
                if pod['metadata']['uid'] != ref['uid'] or address['ip'] != pod['status']['podIP']:
                    return False
                raw = kubectl('-n', namespace, 'exec', ref['name'], '--', 'sh', '-ec', 'cat /proc/net/tcp; if test -r /proc/net/tcp6; then cat /proc/net/tcp6; fi').stdout.decode()
                rows = [line.split() for line in raw.splitlines()]
                if not any(len(row) >= 4 and row[3] == '0A' and row[1].endswith(f':{target:04X}') and row[1].split(':')[0] in ('0'*8, '0'*32) for row in rows):
                    return False
                found = True
        return found
    except Exception:
        return None


######################################################################################################################################################
# web_listener 関数
# 転送先からHTTP応答かTLS証明書が届くことを確認する。認証の判定には使わない。
######################################################################################################################################################
def web_listener(namespace, service, port):
    from apps import forward
    from http.client import HTTPConnection, HTTPSConnection
    from urllib.parse import urlsplit
    import ssl
    try:
        with forward(namespace, service, port) as base:
            local = urlsplit(base).port
            if port == 443:
                channel = HTTPSConnection('127.0.0.1', local, timeout=5, context=ssl.create_default_context())
            else:
                channel = HTTPConnection('127.0.0.1', local, timeout=5)
            try:
                channel.request('GET', '/')
                return 100 <= channel.getresponse().status <= 599
            except ssl.SSLCertVerificationError:
                return True
            finally:
                channel.close()
    except Exception:
        return None


######################################################################################################################################################
# effective_timer 関数
# 時限公開の実行識別子、両ワーカーの予約と管理機の実効期限を取得する。
######################################################################################################################################################
def effective_timer(settings, state):
    if settings is None:
        return None
    from core.operations_runtime import Remote
    from network.timed_publication import REMOTE, WORKERS
    try:
        row = json.loads((state / 'publication-test.json').read_text())
        remote = Remote(settings)
        uid = (state / 'cluster-uid').read_text().strip()
        if not uid or row['cluster_uid'] != uid or uuid.UUID(hex=row['run']).hex != row['run'] or type(row['deadline']) is not int:
            return {'invalid': True}
        for name in ('ubuntu-101', *WORKERS):
            script = 'set -e\nsystemctl is-active --quiet linux-publication-test.timer\n'
            script += 'systemctl list-timers --all --output=json linux-publication-test.timer\n'
            if name in WORKERS:
                script += 'cat ' + REMOTE + '/record.json\n'
            else:
                script += 'systemctl show --property=Description --value linux-publication-test.timer\n'
            raw = remote.run(name, script, read_only=True, timeout=8).stdout.decode()
            timers, end = json.JSONDecoder().raw_decode(raw.strip())
            record = raw.strip()[end:].strip()
            if len(timers) != 1 or timers[0]['unit'] != 'linux-publication-test.timer' or timers[0]['next'] != row['deadline'] * 1000000:
                return {'invalid': True}
            if name in WORKERS:
                if json.loads(record) != dict(row, worker=name):
                    return {'invalid': True}
            elif record != 'Temporary publication closure ' + row['run']:
                return {'invalid': True}
        return row
    except Exception:
        return None


######################################################################################################################################################
# timer_result 関数
# 初回と再開を分け、延長・同じ予約の流用と欠測を区別する。
######################################################################################################################################################
def timer_result(first, second):
    if any(row and row.get('invalid') for row in (first, second)):
        return 'NG'
    if not first or not second:
        return '未確認'
    return 'OK' if first['run'] != second['run'] and second['deadline'] <= first['deadline'] else 'NG'


######################################################################################################################################################
# stopped 関数
# Webの閉鎖は専用Tunnelの接続一覧と配備を併せて判定する。
######################################################################################################################################################
def stopped(settings, state):
    from confirmation.recovery.confirmation_operations import web_closure
    from network.publication import tunnel_empty
    from network import cloudflare_initial as cloud
    try:
        if not all(web_closure(state).values()):
            return 'NG'
        return 'OK' if tunnel_empty(cloud.resolve(settings)) else 'NG'
    except Exception:
        return '未確認'


######################################################################################################################################################
# counter_sample 関数
# 規則が未配備でも他の観測を続ける。
######################################################################################################################################################
def counter_sample(settings, name):
    try:
        return counters(settings, name)
    except Exception:
        return None


######################################################################################################################################################
# registered_ipv6 関数
# 登録した宛先と実機の全公開アドレス、転送制限を確認する。
######################################################################################################################################################
def registered_ipv6(settings, plan):
    import ipaddress
    from core.operations_runtime import Remote
    from confirmation.configuration.confirmation_boundaries import ipv6
    try:
        if not ipv6(settings) or not forwards(plan):
            return 'NG'
        remote = Remote(settings)
        found = set()
        for name in remote.hosts:
            data = remote.run(name, 'ip -j -6 address show scope global\n', read_only=True)
            for interface in json.loads(data.stdout):
                for row in interface['addr_info']:
                    address = ipaddress.IPv6Address(row['local'])
                    if address.is_global:
                        found.add(address)
        return 'OK' if found == {ipaddress.IPv6Address(plan['ipv6'])} else '未確認'
    except Exception:
        return '未確認'


######################################################################################################################################################
# stop_publication 関数
# 通常閉鎖の失敗時は予約済みの緊急遮断と通知を試みて異常終了する。
######################################################################################################################################################
def stop_publication(settings, state):
    try:
        command(['bash', str(ROOT / 'platforms/setup/setup.sh'), 'unpublish'], timeout=90 + 300, env=dict(os.environ, LINUX_EXTERNAL_STOP='1'))
    except BaseException:
        emergency(settings, state)
        raise


######################################################################################################################################################
# verified_closed 関数
# 両経路の遮断が確定しない場合は以後の再公開を禁止する。
######################################################################################################################################################
def verified_closed(settings, state, result):
    states = [result.get(key) for key in ('W09-02', 'W09-03')]
    if 'NG' in states:
        emergency(settings, state)
    return states == ['OK', 'OK']


######################################################################################################################################################
# emergency 関数
# 両機の時限遮断を即時発動し、ゲームとTunnelを独立に閉じて管理者へ通知する。
######################################################################################################################################################
def emergency(settings, state, *, subject='外部試験'):
    from core.operations_runtime import Remote
    from network.timed_publication import REMOTE, WORKERS
    from network.publication import close_tunnel, request_stop, stop_routes
    from maintenance.health_operations import security_notify
    from core.automation_runtime import time_limit
    if settings is None:
        return
    failures = []
    deadline = time.monotonic() + 90
    guards = {}
    if subject not in ('通常公開', '保守復帰時', 'Access異常時') or (state / 'publication-test.json').exists():
        for worker in WORKERS:
            guards[worker] = lambda name=worker: Remote(settings).run(name, 'python3 ' + REMOTE + '/guard.py boot\n', timeout=40)
    path = state / 'confirmation-emergency.json'
    record = dict(at=time.time(), failed=subject, failures=['game', *guards, 'tunnel'], pending=True)
    try:
        private_write(path, json.dumps(record))
    except Exception:
        failures.append('停止記録')
    recorded = False
    try:
        request_stop(state)
        recorded = True
    except BlockingIOError:
        pass
    except Exception:
        failures.append('公開の印')
    deadline, failed, _ = stop_routes(settings, state, deadline, guards=guards)
    failures.extend(failed)
    if 'tunnel' not in failures:
        try:
            with time_limit(lambda: deadline - time.monotonic()):
                close_tunnel(settings, Path.home(), deadline, emergency=True)
        except (Exception, KeyboardInterrupt):
            failures.append('tunnel')
    if not recorded:
        try:
            request_stop(state, wait=True)
        except Exception:
            failures.append('停止の印')
    message = subject + 'の閉鎖に失敗し緊急遮断を実行。再公開せず実効遮断を確認してください'
    if failures:
        message += '。未完了 ' + ','.join(failures)
    if 'tunnel' in failures:
        message += '。物理機からincident_isolation.py incident-isolateを実行してください'
    record['failures'] = failures
    try:
        private_write(path, json.dumps(record))
    finally:
        security_notify(settings, 'confirmation', 'FAILED', message)
    record['pending'] = False
    private_write(path, json.dumps(record))
