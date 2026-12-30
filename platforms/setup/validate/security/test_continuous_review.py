######################################################################################################################################################
# ファイル   : test_continuous_review.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""公開連携、期限、GitHubとクラスタの制限を外部接続なしで確かめる。"""
import copy
from datetime import datetime, timezone, timedelta
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch
from urllib.parse import unquote
import zipfile

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from security import review_queue as queue, review_checks as checks, codeql_gate, github_rules, security_health, security_review

ROOT = Path(__file__).resolve().parents[4]
SETUP = ROOT / 'platforms/setup'
NOW = datetime(2027, 4, 30, 12, tzinfo=timezone.utc)
SHA = 'a' * 40


######################################################################################################################################################
# workflow_list 関数
# 公開APIの一覧を手元の資材から模擬する。
######################################################################################################################################################
def workflow_list():
    rows = [{'path': p.relative_to(ROOT).as_posix(), 'state': 'active'} for p in (ROOT/'.github/workflows').glob('*.yml')]
    return {'total_count': len(rows), 'workflows': rows}


######################################################################################################################################################
# ticket 関数
# 機械の票を作る。
######################################################################################################################################################
def ticket(rule='Q1', days=0, ready=False):
    date = (NOW - timedelta(days=days)).isoformat()
    labels = [{'name': queue.LABEL}] + ([{'name': queue.READY}] if ready else [])
    return dict(number=1, user=dict(login='github-actions[bot]', id=41898282, type='Bot'), labels=labels, title=rule + ' ' + SHA, state='open', created_at=date, updated_at=date)


######################################################################################################################################################
# ContinuousTestsクラス
# 運用の境界を固定する。
######################################################################################################################################################
class ContinuousTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_aiメソッド
    # 作者とラベルの両方、優先度、再起動後の上限と権限を照合する。
    ##################################################################################################################################################
    def test_ai(self):
        item = ticket()
        for other in (dict(item, user={'id': 1}), dict(item, labels=[]), dict(item, pull_request={}), dict(item, title=item['title'] + ' text')):
            self.assertFalse(queue.owned(other))
            self.assertIsNone(queue.select([other], NOW))
        rows = [ticket(rule) for rule in ('N3', 'N2', 'N1', 'Q1', 'E2', 'E1')]
        for row in reversed(rows[:]):
            self.assertEqual(row, queue.select(rows, NOW))
            rows.pop()
        for days in ([0], [1, 2, 6]):
            used = [dict(ticket('N1', day, True), state='closed') for day in days]
            self.assertIsNone(queue.select(used + [item], NOW))
        self.assertIsNone(queue.select([item, ticket('N1', 8, True)], NOW))
        self.assertEqual(item, queue.select([item, dict(ticket('N1', 8, True), state='closed')], NOW))
        self.assertEqual((1, 3, 1), (queue.DAILY, queue.WEEKLY, queue.RETURNS))
        with tempfile.TemporaryDirectory() as folder:
            output = Path(folder)/'records'
            with patch.dict(os.environ, GITHUB_OUTPUT=str(output)):
                queue.receipt(lambda *a: self.fail(), [item], set(), NOW)
                self.assertFalse(output.exists())
                queue.receipt(lambda *a: None, [item], {item['title']}, NOW)
                self.assertEqual('receipt=1-Q1-' + SHA, output.read_text().strip())
                with self.assertRaises(ValueError):
                    queue.receipt(lambda *a: None, [ticket(ready=True)], set(), NOW)

    ##################################################################################################################################################
    # test_reviewメソッド
    # 月末、重要変更、応答消失後の再試行を確認する。
    ##################################################################################################################################################
    @patch.dict(os.environ, GITHUB_REPOSITORY='fixture/Linux')
    def test_review(self):
        row = dict(ticket(), state='closed', closed_at=NOW.replace(month=1, day=31).isoformat())
        self.assertFalse(queue.tickets([row], SHA, NOW - timedelta(seconds=1), lambda *_: ['README.md']))
        self.assertTrue(queue.tickets([row], SHA, NOW, lambda *_: []))
        for f in ['.github/workflows/test.yml', 'platforms/setup/network/entry.py', 'permissions', 'secret', 'auth.py']:
            wanted = queue.tickets([row], 'b' * 40, NOW - timedelta(days=1), lambda *_: [f])
            self.assertTrue(wanted)
            self.assertNotIn(f, next(iter(wanted.values())))
        saved = []

        ##############################################################################################################################################
        # api 関数
        # 作成だけ成功し、応答を失う。
        ##############################################################################################################################################
        def api(path, value=None):
            if value:
                saved.append(dict(ticket(), title=value['title']))
                raise OSError()
            return list(saved)
        with self.assertRaises(OSError):
            queue.submit(api, [], wanted)
        self.assertFalse(queue.tickets(queue.issues(api), SHA, NOW, lambda *_: self.fail('未完了の票を再作成しようとしました')))
        self.assertEqual(1, len(saved))

    ##################################################################################################################################################
    # test_proposalメソッド
    # 外部の作者、fork、別commitでは候補を返さない。
    ##################################################################################################################################################
    def test_proposal(self):
        owner = {'login': 'fixture'}
        repo = 'fixture/Linux'
        pr = dict(user=owner, head=dict(ref='automation/reviewed-versions', sha=SHA, repo={'full_name': repo}))
        run = dict(head_sha=SHA, actor=owner, conclusion='success')

        ##############################################################################################################################################
        # api 関数
        # PRと検査の公開情報を返す。
        ##############################################################################################################################################
        def api(path):
            return [pr] if path.startswith('/pulls') else {'workflow_runs': [run]}

        for source, change in [(pr, dict(user={'login': 'other'})), (pr['head'], dict(repo={'full_name': 'other/Linux'})), (run, dict(head_sha='b' * 40)), (run, dict(actor={'login': 'other'}))]:
            with patch.dict(source, change):
                self.assertFalse(queue.proposal(api, repo))
        self.assertEqual({'N1 ' + SHA: 'N1'}, queue.proposal(api, repo))
        run['conclusion'] = 'failure'
        self.assertEqual({'E2 ' + SHA: 'E2'}, queue.proposal(api, repo))

    ##################################################################################################################################################
    # test_dailyメソッド
    # 固定の受け渡し形式で確認し、不足や古い結果は失敗させる。
    ##################################################################################################################################################
    def test_daily(self):
        finding = dict(id='CVE-2027-1234', ecosystem='Maven', name='sample', version='1', fixed=['2'], severity='high', suppressed=False, deadline=(NOW + timedelta(days=3)).isoformat())
        good = dict(schema=1, checked_at=NOW.isoformat(), status='complete', findings=[finding], errors=[], unverified=[], accepted=['sample'], propose=True)
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, 'w') as archive:
            archive.writestr('result.json', json.dumps(good))
        run = dict(id=1, head_sha=SHA, head_branch='main', event='schedule', created_at=NOW.isoformat(), status='completed', conclusion='success')
        job = dict(name='review', conclusion='success')
        optional = []
        proof = dict(name='audit-1', conclusion='success')
        artifacts = [{'id': 2, 'name': 'component-audit', 'expired': False, 'size_in_bytes': 200}]

        ##############################################################################################################################################
        # api 関数
        # mainの実行と対応するartifactを返す。
        ##############################################################################################################################################
        def api(path, **options):
            if path == '/actions/workflows?per_page=100':
                return workflow_list()
            if 'workflows' in path:
                self.assertRegex(path, r'/workflows/(component-audit|security-review)[.]yml/runs')
                if 'security-review' in path:
                    return {'workflow_runs': [dict(run, id=2, display_title='AI review on'), run]}
                return {'workflow_runs': [run]}
            if '/jobs?' in path:
                self.assertIn('/runs/1/jobs?', path)
                records = [job, dict(name='review-none', conclusion='success', steps=[proof]), *optional]
                return {'total_count': len(records), 'jobs': records}
            if 'runs' in path:
                return {'artifacts': artifacts}
            if 'issues' in path:
                return [ticket()]
            return stream.getvalue()
        self.assertEqual((True, run), queue.audit(api, NOW))
        with patch.object(checks, 'github', side_effect=lambda settings, path: api(path)):
            self.assertEqual(({'S07-01': True, 'S07-02': True}, 1), checks.evidence({}, NOW.timestamp()))
            optional.append(dict(name='changes', conclusion='skipped'))
            self.assertEqual(({'S07-01': True, 'S07-02': True}, 1), checks.evidence({}, NOW.timestamp()))
            for change in (dict(name='unexpected'), dict(conclusion='failure')):
                with patch.dict(optional[0], change):
                    self.assertFalse(any(checks.evidence({}, NOW.timestamp())[0].values()))
            with patch.dict(proof, name='audit-2'):
                self.assertFalse(checks.evidence({}, NOW.timestamp())[0]['S07-01'])
            with patch.dict(job, conclusion='skipped'):
                self.assertFalse(any(checks.evidence({}, NOW.timestamp())[0].values()))
            run['head_branch'] = 'other'
            self.assertFalse(any(checks.evidence({}, NOW.timestamp())[0].values()))
        with self.assertRaises(ValueError):
            queue.audit(api, NOW)
        self.assertTrue(queue.daily(dict(good, accepted=[]), NOW))
        del good['accepted']
        with self.assertRaises(ValueError):
            queue.daily(good, NOW)
        good['accepted'] = ['sample']
        for change in [dict(accepted='x'), dict(accepted=['']), dict(accepted=[1]), dict(status='partial'), dict(unverified=['x']), dict(errors=['x']), dict(checked_at=(NOW - timedelta(hours=37)).isoformat()), dict(propose=False)]:
            with self.assertRaises(ValueError):
                queue.daily(dict(good, **change), NOW)

    ##################################################################################################################################################
    # test_exceptionメソッド
    # 期限接近と失効を再通知し、理由や告知を外部へ出さない。
    ##################################################################################################################################################
    def test_exception(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(security_health, 'cluster_issues', return_value={}), patch('security.node_guard_control.verify_remote'), patch('maintenance.health_operations.security_notify') as notice:
            state = Path(tmp)
            now = datetime.now(timezone.utc)
            until = (now + timedelta(days=4)).date().isoformat()
            args = (state, 'CVE-2026-12345', 'high', now.date().isoformat())
            for kw in (dict(reason=' '), dict(until=until), dict(reason='a', until=now.date().isoformat())):
                with self.assertRaises(Exception):
                    security_review.record(*args, **kw)
            security_review.record(*args, reason='PRIVATE', until=until)
            self.assertIn('review-exception', security_health.check({}, state)['active'])
            with patch('time.time', return_value=now.timestamp() + 5 * 86400):
                self.assertIn('cve-2026-12345', security_health.check({}, state)['overdue'])
            self.assertEqual(2, notice.call_count)
            self.assertNotRegex(str(notice.call_args_list), 'PRIVATE|12345')
            self.assertEqual(['安全確認の記録を確認してください', '安全確認の期限を過ぎました。非公開の記録を確認してください'], [call.args[3] for call in notice.call_args_list])

    ##################################################################################################################################################
    # test_codeql_countsメソッド
    # 公開するのは判定の種類と件数だけに限る。
    ##################################################################################################################################################
    def test_codeql_counts(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            rule = dict(id='private-rule', properties={'security-severity': '7.0'})
            finding = dict(ruleId=rule['id'], message=dict(text='private-path:99'))
            run = dict(tool=dict(driver=dict(name='CodeQL', rules=[rule])), results=[finding, finding])
            for value, summary in (
                (dict(runs=[run]), '重大度7以上の検出あり: 2件'),
                (dict(runs=[dict(run, results=[dict(ruleId='unknown')])]), '解析の失敗・不明な形式: 1件'),
                (dict(runs=[dict(run, invocations=[dict(executionSuccessful=False)])]), '解析の失敗・不明な形式: 1件'),
                (None, '解析の失敗・不明な形式: 1件')
            ):
                with self.subTest(summary=summary):
                    (folder / 'private.sarif').write_text(json.dumps(value), encoding='utf-8')
                    result = subprocess.run([sys.executable, '-X', 'utf8', codeql_gate.__file__, folder], capture_output=True)
                    self.assertEqual(1, result.returncode)
                    self.assertEqual(summary, (result.stdout + result.stderr).decode().strip())

    ##################################################################################################################################################
    # test_codeql_uploadメソッド
    # mainへの登録だけが書き込め、他の実行でも全言語を判定する。
    ##################################################################################################################################################
    def test_codeql_upload(self):
        workflow = yaml.safe_load((ROOT / '.github/workflows/validate.yml').read_text(encoding='utf-8'))
        jobs = workflow['jobs']
        self.assertEqual({'contents': 'read'}, workflow['permissions'])
        self.assertEqual(['codeql-main'], [key for key, job in jobs.items() if job.get('permissions', {}).get('security-events') == 'write'])
        self.assertEqual("github.event_name == 'push' && github.ref == 'refs/heads/main'", jobs['codeql-main']['if'])
        self.assertEqual("github.event_name != 'push'", jobs['codeql']['if'])
        for key, upload in [('codeql', 'never'), ('codeql-main', 'always')]:
            job = jobs[key]
            self.assertIn(key, jobs['pr-gate']['needs'])
            self.assertEqual(jobs['codeql']['strategy'], job['strategy'])
            self.assertEqual('security-extended', job['steps'][1]['with']['queries'])
            self.assertEqual(upload, job['steps'][2]['with']['upload'])
            self.assertFalse(job['steps'][2]['with']['upload-database'])
            self.assertIn('codeql_gate.py', job['steps'][-1]['run'])
            self.assertEqual('always()', job['steps'][-1]['if'])
            for step in job['steps'][:-1]:
                self.assertRegex(step['uses'], '@' + queue.SHA + '$')

    ##################################################################################################################################################
    # test_codeql_required_jobsメソッド
    # 実行対象外の一方だけを見送り、実行対象の失敗・見送りを拒否する。
    ##################################################################################################################################################
    def test_codeql_required_jobs(self):
        jobs = yaml.safe_load((ROOT / '.github/workflows/validate.yml').read_text(encoding='utf-8'))['jobs']
        gate = jobs['pr-gate']
        self.assertEqual(set(jobs) - {'pr-gate'}, set(gate['needs']))
        program = gate['steps'][-1]['run'].splitlines()
        self.assertEqual("python3 - <<'PY'", program[0])
        self.assertEqual('PY', program[-1])
        for event in ('push', 'pull_request', 'schedule'):
            inactive = 'codeql' if event == 'push' else 'codeql-main'
            active = 'codeql-main' if event == 'push' else 'codeql'
            for key, status in ((inactive, 'skipped'), (active, 'skipped'), (active, 'failure'), ('python-validate', 'cancelled')):
                results = {name: dict(result='success') for name in gate['needs']}
                results[inactive]['result'] = 'skipped'
                results[key]['result'] = status
                env = dict(os.environ, GITHUB_EVENT_NAME=event, RESULTS=json.dumps(results))
                result = subprocess.run([sys.executable, '-c', '\n'.join(program[1:-1])], env=env)
                self.assertEqual(key == inactive, result.returncode == 0)

    ##################################################################################################################################################
    # test_roles_end_without_blank_linesメソッド
    # 役割定義の末尾は改行1つにし、手元の検査にも反映する。
    ##################################################################################################################################################
    def test_roles_end_without_blank_lines(self):
        config = yaml.safe_load((ROOT / '.config/yamllint.yml').read_text(encoding='utf-8'))
        for path in (SETUP / 'roles').rglob('*'):
            if path.suffix in ('.yml', '.yaml'):
                self.assertFalse(path.read_bytes().endswith(b'\n\n'), path.name)
        self.assertEqual(0, config['rules']['empty-lines']['max-end'])

    ##################################################################################################################################################
    # test_codeqlメソッド
    # 正しいSARIFだけを採用し、高以上を拒否する。
    ##################################################################################################################################################
    def test_codeql(self):
        with tempfile.TemporaryDirectory() as tmp:
            folder = Path(tmp)
            self.assertFalse(codeql_gate.passes(folder))
            for score, expected in [('6.9', True), ('7.0', False), ('9.8', False), ('nan', False)]:
                rule = {'id': 'x', 'properties': {'security-severity': score}}
                run = dict(tool=dict(driver=dict(name='CodeQL'), extensions=[dict(rules=[rule])]), results=[dict(ruleId='x')])
                (folder / 'a.sarif').write_text(json.dumps({'runs': [run]}))
                self.assertIs(codeql_gate.passes(folder), expected)

    ##################################################################################################################################################
    # test_parallel_markingメソッド
    # 日次受付とPRの初回ラベル作成が重なっても、同じIssueと印を重ねない。
    ##################################################################################################################################################
    def test_parallel_marking(self):
        from concurrent.futures import ThreadPoolExecutor
        from threading import Barrier, Lock
        workflow = yaml.safe_load((ROOT / '.github/workflows/security-review.yml').read_bytes())
        self.assertEqual("security-review-${{ github.event_name == 'workflow_run' && 'labels' || github.event_name == 'push' && github.run_id || 'issues' }}", workflow['concurrency']['group'])
        self.assertFalse(workflow['concurrency']['cancel-in-progress'])
        start = Barrier(2, timeout=10)
        lock = Lock()
        labels = {queue.LABEL, queue.READY}
        marked, created = set(), []

        ##############################################################################################################################################
        # api 関数
        # 両者に同じ初回一覧を返し、後からのラベル作成を拒否する。
        ##############################################################################################################################################
        def api(path, payload=None):
            if path.startswith('/labels?'):
                present = labels.copy()
                if queue.HUMAN not in present:
                    start.wait()
                return [dict(name=name) for name in present]
            if path == '/labels':
                with lock:
                    if payload['name'] in labels:
                        raise subprocess.CalledProcessError(1, ['gh'])
                    labels.add(payload['name'])
                return
            if path.startswith('/pulls?state=open&base=main&head='):
                return []
            if path.startswith('/pulls?'):
                return [dict(number=3, labels=[])]
            if path == '/pulls/3':
                return dict(changed_files=1)
            if path.startswith('/pulls/3/files?'):
                return [dict(filename='.github/workflows/sample.yml')]
            if path == '/issues/3/labels':
                with lock:
                    marked.update(payload['labels'])
                    return [dict(name=name) for name in marked]
            if path.startswith('/issues?'):
                return list(created)
            if path == '/issues':
                self.assertEqual('Q1 ' + SHA, payload['title'])
                created.append(ticket())
                return created[-1]
            if path.startswith('/actions/workflows/validate'):
                return dict(workflow_runs=[])
            self.fail(path)

        with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, GITHUB_OUTPUT=str(Path(tmp) / 'out'), AI_ENABLED='false'):
            with patch.object(queue.subprocess, 'check_output', return_value=b''), patch.object(queue, 'audit', return_value=(False, dict(id=1, conclusion='success'))):
                with ThreadPoolExecutor(2) as pool:
                    tasks = [pool.submit(queue.review, api, event, 'owner/Linux', SHA, NOW) for event in ('schedule', 'workflow_run')]
                    for task in tasks:
                        task.result()
                queue.review(api, 'push', 'owner/Linux', SHA, NOW)
        self.assertEqual(1, len(created))
        self.assertEqual({queue.HUMAN}, marked)

    ##################################################################################################################################################
    # test_workflowsメソッド
    # 全workflow、全jobとmain保護を突き合わせる。
    ##################################################################################################################################################
    def test_workflows(self):
        docs = {f.stem: yaml.safe_load(f.read_text(encoding='utf-8')) for f in (ROOT / '.github/workflows').glob('*.yml')}
        audit = docs['component-audit']
        self.assertNotIn('pull_request', audit[True])
        self.assertIn('schedule', audit[True])
        self.assertIn('LINUX_AUTOMATION', str(audit))
        self.assertIn('component-audit', str(audit['jobs']))
        self.assertEqual(set('build-release confirmation-production local-tools-check production-guard public-health test validate version-proposal security-review component-audit'.split()), set(docs))
        guard = (ROOT/'.github/workflows/production-guard.yml').read_text(encoding='utf-8')
        self.assertNotRegex(guard, '本番runner|local runner')
        guarded = set()
        for name, doc in docs.items():
            triggers = set(doc[True])
            self.assertFalse(triggers - {'pull_request', 'push', 'workflow_call', 'workflow_dispatch', 'schedule', 'workflow_run'})
            for key, job in doc['jobs'].items():
                if 'uses' in job:
                    self.assertEqual('./.github/workflows/production-guard.yml', job['uses'])
                    continue
                runner = job['runs-on']
                self.assertEqual('ubuntu-24.04', runner)
                self.assertNotIn('cache:', yaml.safe_dump(job))
                sensitive = 'secrets.' in str(job).replace('check_secrets.sh', '') or 'secrets[' in str(job) or runner == ['self-hosted'] or 'write' in job.get('permissions', doc['permissions']).values()
                if name == 'component-audit' and 'secrets.' in str(job).replace('check_secrets.sh', ''):
                    self.assertIn(job.get('environment'), ['production', {'name': 'production'}])
                if name == 'validate' and key == 'codeql-main':
                    self.assertEqual("github.event_name == 'push' && github.ref == 'refs/heads/main'", job['if'])
                    self.assertEqual({'contents': 'read', 'security-events': 'write'}, job['permissions'])
                    self.assertNotIn('secrets.', str(job))
                    self.assertNotIn('secrets[', str(job))
                elif sensitive:
                    self.assertIn("github.ref == 'refs/heads/main'", job['if'])
                    self.assertNotIn('pull_request', triggers)
                if name in ('version-proposal', 'public-health', 'security-review', 'component-audit') and sensitive:
                    self.assertEqual('production', job.get('environment'))
                    guarded.add(name)
        self.assertEqual({'version-proposal', 'public-health', 'security-review', 'component-audit'}, guarded)
        self.assertEqual(['linux-main-history', 'linux-main-pr', 'linux-results', 'linux-main-merge'], [p['name'] for p in github_rules.policies(dict(type='User', id=42))])
        analysis = docs['validate']['jobs']['codeql']
        self.assertEqual(['actions', 'java-kotlin', 'javascript-typescript', 'python'], analysis['strategy']['matrix']['language'])
        self.assertIn('codeql', docs['validate']['jobs']['pr-gate']['needs'])
        self.assertIn('codeql_gate.py', analysis['steps'][-1]['run'])
        for step in analysis['steps'][:-1]:
            self.assertRegex(step['uses'], '@' + queue.SHA + '$')
        self.assertEqual('never', analysis['steps'][2]['with']['upload'])
        self.assertEqual('15 0 * * 4', docs['validate'][True]['schedule'][0]['cron'])
        self.assertEqual('45 21 * * *', docs['security-review'][True]['schedule'][0]['cron'])
        self.assertIn('vars.LINUX_AUTOMATION', docs['security-review']['jobs']['review']['if'])
        self.assertIn('vars.LINUX_AI_ENABLED', str(docs['security-review']))

    ##################################################################################################################################################
    # test_local_maintenanceメソッド
    # 共通排他、解体見送り、初期化の保護を確認する。
    ##################################################################################################################################################
    def test_local_maintenance(self):
        script = (SETUP/'tools/minecraft-maintenance.sh').read_text(encoding='utf-8')
        for part in ('flock -n 9', 'minecraft-initial-guard.sh', 'confirmation-maintenance.json', 'require_controller', 'pvc-emergency-start', 'pvc-emergency-finish', 'bluemap-reload'):
            self.assertIn(part, script)
        self.assertNotIn('registration-token', (SETUP/'roles/control_plane/tasks/github_integration.yml').read_text(encoding='utf-8'))
        self.assertNotIn('versions/runner', (ROOT/'platforms/settings/versions.lock.json').read_text(encoding='utf-8'))
        self.assertNotIn('self-hosted', (ROOT/'platforms/settings/settings_secret_template.yml').read_text(encoding='utf-8'))

    ##################################################################################################################################################
    # test_migrationメソッド
    # mainの保護、既知の移行対象、余分な例外を照合する。
    ##################################################################################################################################################
    def test_migration(self):
        from bootstrap.github_environment import POLICY
        base = '/repos/fixture/Linux'
        secret = {'name': 'RENOVATE_TOKEN'}
        policy = github_rules.policies(dict(type='User', id=42))
        config = dict(github=dict(owner='fixture', repo='Linux', token='fixture'))
        for enabled, result in ((True, None), (False, True), (False, False), (False, PermissionError())):
            repo = dict(private=False, owner=dict(type='User', id=42), delete_branch_on_merge=enabled)
            calls = [[dict(read_only=False, key='ssh-ed25519 fixture')], [], repo]
            if not enabled:
                calls.append(result if isinstance(result, Exception) else dict(delete_branch_on_merge=result))
            for i, rule in enumerate(policy, 1):
                calls.extend([dict(id=i), rule])
            client = Mock(side_effect=calls)
            if enabled or result is True:
                github_rules.ensure(config, 'ssh-ed25519 fixture', client)
            else:
                with self.assertRaises(PermissionError if isinstance(result, Exception) else ValueError):
                    github_rules.ensure(config, 'ssh-ed25519 fixture', client)
            changes = [call for call in client.call_args_list if call.kwargs.get('method') == 'PATCH']
            self.assertEqual(int(not enabled), len(changes))
            if changes:
                self.assertEqual((base, 'fixture'), changes[0].args)
                self.assertEqual({'delete_branch_on_merge': True}, changes[0].kwargs['data'])
        rows = {
            '': dict(private=False, default_branch='main', full_name='fixture/Linux', has_issues=True, owner={'type': 'User', 'id': 42}),
            '/environments/production': dict(name='production', deployment_branch_policy=POLICY),
            '/environments/production/deployment-branch-policies?per_page=100': dict(total_count=1, branch_policies=[dict(name='main', type='branch')]),
            '/environments/production/secrets?per_page=100': dict(total_count=1, secrets=[secret]),
            '/actions/secrets?per_page=100': dict(total_count=1, secrets=[secret]),
            '/actions/secrets?per_page=1': dict(total_count=0),
            '/environments?per_page=100': dict(total_count=1, environments=[dict(name='production')]),
            '/rulesets?includes_parents=true&per_page=100': [{'id': 1}, {'id': 2}, {'id': 3}, {'id': 4}],
            '/actions/workflows?per_page=100': workflow_list(),
            '/actions/runners?per_page=1': dict(total_count=0,runners=[]),
            '/keys?per_page=100': [dict(read_only=False)],
            '/actions/permissions/workflow': dict(default_workflow_permissions='read', can_approve_pull_request_reviews=False),
            '/rulesets/3': policy[2], '/rulesets/4': policy[3],
            '/rulesets/1': policy[0], '/rulesets/2': policy[1]
        }
        missing = [row for row in workflow_list()['workflows'] if not row['path'].endswith('/component-audit.yml')]
        deleted = []

        ##############################################################################################################################################
        # api 関数
        # 応答の一部を変えて再試行する。
        ##############################################################################################################################################
        def api(path, token='', method='GET', data=None):
            if path.startswith('/apps/'):
                return {}
            if method == 'DELETE':
                deleted.append(path)
                return None
            return rows[path.removeprefix(base)]

        settings = dict(github=dict(owner='fixture', repo='Linux', token='fixture'), features={'discord': False})
        github_rules.verify_operations(settings, api)
        self.assertEqual([base + '/actions/secrets/RENOVATE_TOKEN'], deleted)
        for key, value in [
            ('/actions/secrets?per_page=100', dict(total_count=1, secrets=[dict(name='UNMANAGED')])),
            ('/environments/production/secrets?per_page=100', dict(total_count=0, secrets=[])),
            ('/rulesets/2', dict(policy[1], bypass_actors=[dict(actor_type='Integration')])),
            ('/actions/runners?per_page=1', dict(total_count=1, runners=[{}])),
            ('/keys?per_page=100', []),
            ('/actions/workflows?per_page=100', dict(total_count=0, workflows=[])),
            ('/actions/workflows?per_page=100', dict(total_count=len(missing), workflows=missing)),
            ('/rulesets/3', dict(policy[2], rules=[])),
            ('/rulesets/4', dict(policy[3], rules=[])),
            ('/rulesets/4', dict(policy[3], bypass_actors=policy[1]['bypass_actors'] + [dict(actor_type='User', actor_id=42, bypass_mode='always')])),
            ('/rulesets/1', dict(policy[0], enforcement='disabled'))
        ]:
            with patch.dict(rows, {key: value}), self.assertRaises(ValueError):
                github_rules.verify_operations(settings, api)
        for f in ('versions/proposal_setup.py', 'network/external_monitor.py'):
            source = (SETUP / f).read_text(encoding='utf-8')
            self.assertIn('/environments/production/secrets/', source)
            self.assertNotIn('/actions/secrets/', source)

    ##################################################################################################################################################
    # test_driftメソッド
    # 配布するRoleとServiceから作った模擬応答を1箇所ずつ変える。
    ##################################################################################################################################################
    def test_drift(self):
        from validate.crosscutting.test_validate_settings import valid_settings
        config = valid_settings()
        config["network"]["service_ips"].update(grafana="test-grafana", alertmanager="test-alertmanager", prometheus="test-prometheus")
        app = ROOT / 'platforms/kubernetes/apps'
        account = {'metadata': {'name': 'default'}}
        with patch.object(checks, 'resource', side_effect=lambda kind, **kw: {'items': [account] if kind == 'serviceaccount' else []}) as resource:
            checks.access(config)
            for kind in ('role', 'rolebinding', 'serviceaccount'):
                resource.side_effect = lambda target, **kw: {'items': [account] if (target == kind) != (target == 'serviceaccount') else []}
                with self.assertRaises(ValueError):
                    checks.access(config)
        services = []
        for name in ('homepage/homepage-deployment', 'minecraft/minecraft-deployment', 'minecraft/minecraft-proxy', 'mariadb-phpmyadmin/mariadb-phpmyadmin-phpmyadmin-deployment', 'navidrome/navidrome-deployment'):
            for doc in yaml.safe_load_all((app / (name + '.yml')).read_text(encoding='utf-8')):
                if doc and doc.get('kind') == 'Service' and doc['spec']['type'] == 'LoadBalancer':
                    services.append(doc)
        for name, ports in [('argocd', [80, 443]), ('grafana', [80]), ('alertmanager', [9093]), ('prometheus', [9090])]:
            spec = dict(type='LoadBalancer', loadBalancerIP=config['network']['service_ips'][name], externalTrafficPolicy='Local', ports=[dict(port=p) for p in ports])
            services.append(dict(spec=spec, metadata=dict(namespace='argocd' if name == 'argocd' else 'monitoring')))
        for service in services:
            service['status'] = dict(loadBalancer=dict(ingress=[dict(ip=service['spec']['loadBalancerIP'])]))
        checks.entrances(config, services)
        for extra in [{'type': 'NodePort'}, {'externalIPs': ['test']}]:
            with self.assertRaises(ValueError):
                checks.entrances(config, services + [dict(spec=extra)])
        with self.assertRaises(ValueError):
            checks.entrances(config, services[:-1])
        with patch.object(checks.public_security, 'verify', side_effect=ValueError()), self.assertRaises(ValueError):
            checks.boundaries(config)

    ##################################################################################################################################################
    # test_manualsメソッド
    # 時刻、入口、担当と練習の条件を手順書へ結び付ける。
    ##################################################################################################################################################
    def test_manuals(self):
        text = (ROOT / 'docs/operations.md').read_text(encoding='utf-8').split('## 定期的な安全確認')[1]
        setup = (ROOT / 'docs/setup.md').read_text(encoding='utf-8')
        self.assertIn('component-audit.yml', text)
        from maintenance.schedules import JOBS, SLOTS
        for word in (*(f'{h:02}:{m:02}' for h,m in SLOTS), 'windows-review', 'linux-human-review', 'ai-review disable', 'ai-review enable'):
            self.assertIn(word, text)
        self.assertNotIn('AI接続は保留', setup)
        self.assertNotIn('WindowsとMinecraftは接続しません', text)
        connection = setup.split('### AIの接続を確認する', 1)[1]
        self.assertLess(connection.index('保護を確認しました'), connection.index('Only select repositories'))
        self.assertRegex(connection, r'operations.*保護を確認しました.*(?:一度|1回)')
        self.assertLess(connection.index('ai-review enable'), connection.index('練習'))
        self.assertRegex(connection, r'Only select repositories.*Linux.*Windows.*(?:だけ|のみ).*Minecraft.*(?:ない|禁止)')
        self.assertRegex(setup, r'operations.*github\.token.*PAT')
        for app in ('chatgpt-codex-connector', 'claude'):
            self.assertIn('https://github.com/apps/' + app + ')', setup)
        manual = (SETUP/'tools/confirmation-test.md').read_text(encoding='utf-8')
        items = yaml.safe_load((ROOT / 'docs/confirmation-test.yml').read_bytes())['items']
        self.assertIn(str(len(items)) + '項目', manual)
        self.assertNotRegex(setup + text + manual, r'(?<![A-Za-z0-9])(?:T(?:0[1-9]|1[0-9]|2[0-3])|R1[0-9]{2}|G[0-9]+)(?![A-Za-z0-9])')
        self.assertNotIn('\n\n\n', (ROOT/'docs/operations.md').read_text(encoding='utf-8'))
        self.assertIn(str(len(items)) + '項目', text)
        for label, category in (('PR', '自動（PR）'), ('毎週', '自動（毎週）'), ('変更直後', '自動（変更の直後）'), ('コマンド', 'コマンド（理由）')):
            count = sum(item['execution_class'] == category for item in items)
            self.assertGreater(count, 0)
            self.assertRegex(text, rf'{label}[^\d\n]{{0,5}}{count}(?!\d)')
        self.assertIn('linux-confirmation.timer', text)
        self.assertIn('直近7日3件', setup)
        self.assertRegex(text, r'Windows.*Linux.*公開.*(?:出しません|禁止|転記しません)')
        self.assertIn('review-disabled', text)
        self.assertIn('windows-human-review', text)
        for topic in queue.TOPICS:
            self.assertIn('| ' + topic + ' |', text)
        for name in ('validate', 'version-proposal', 'security-review', 'confirmation-production'):
            path = ROOT / '.github/workflows' / (name + '.yml')
            workflow = yaml.safe_load(path.read_text(encoding='utf-8'))
            self.assertIn(workflow['name'], text)
            self.assertIn(path.name, text)
            for scheduled in workflow[True]['schedule']:
                minute, hour, _, _, day = scheduled['cron'].split()
                if name == 'security-review' and hour == '*':
                    self.assertEqual('17 * * * *', scheduled['cron'])
                    self.assertIn('毎時17分', text)
                elif name not in ('version-proposal', 'confirmation-production'):
                    self.assertIn('%02d:%02d' % ((int(hour) + 9) % 24, int(minute)), text)
                    self.assertEqual('*' if name == 'security-review' else '4', day)
        for name in ('check_secrets.sh', 'validate_shell_safety.sh', 'validate_k8s_policy.py', 'security/test_github_rules.py', 'security/test_continuous_review.py'):
            self.assertTrue((SETUP / 'validate' / name).is_file())
            self.assertIn(Path(name).stem, text)
        self.assertIn(('operations-health', 'health --scheduled', '*-*-* 00,06,12,18:00:00 Asia/Tokyo'), JOBS)
        for token in ('1日1件', '直近7日3件', '差し戻しは1回', 'N1', 'N2', 'N3', '--until', '--reason', '公開コマンド集', 'linux-ai-ready', 'linux-review'):
            self.assertIn(token, text)
        for token in ('Only select repositories', 'Usage credits', 'automatic reload', 'Help Improve our AI models', 'Improve the model for everyone', 'LINUX_AI_ENABLED', '停止までの時間', 'Workflows'):
            self.assertIn(token, setup)
        first = connection.split('Only select repositories', 1)[0]
        for option in ('Improve the model for everyone', 'Help Improve our AI models'):
            self.assertIn(option, first)
        self.assertTrue(any('3か月' in row and 'setup.md#aiの接続を確認する' in row for row in text.splitlines()))
        self.assertRegex(setup, r'<a id="tunnel-open"></a>\s*## Cloudflare Tunnelの公開開始')
        for file in ('README.md', 'docs/minecraft.md'):
            self.assertIn('operations.md#定期的な安全確認', (ROOT / file).read_text(encoding='utf-8'))

    ##################################################################################################################################################
    # test_human_labelメソッド
    # 移動元・移動先・不足時の確認印を模擬する。
    ##################################################################################################################################################
    def test_human_label(self):
        from unittest.mock import Mock
        for change, expected in [({'filename': 'docs/setup.md'}, False), ({'filename': '.github/x'}, True), ({'previous_filename': '.github/old'}, True), (None, True)]:
            api = Mock(side_effect=[[{'number': 17, 'labels': []}], {'changed_files': 1}, [change] if change else [], [{'name': queue.HUMAN}]])
            queue.mark_changes(api)
            self.assertEqual(4 if expected else 3, api.call_count)
            if expected:
                self.assertEqual(('/issues/17/labels', {'labels': ['linux-human-review']}), api.call_args.args)
        doc = yaml.safe_load((ROOT/'.github/workflows/security-review.yml').read_text(encoding='utf-8'))
        self.assertIn('completed', doc[True]['workflow_run']['types'])
        self.assertIn('needs.review.outputs.receipt', doc['jobs']['evidence']['name'])
        self.assertEqual('${{ steps.queue.outputs.audit }}', doc['jobs']['review']['outputs']['audit'])
        self.assertEqual('audit-${{ needs.review.outputs.audit }}', doc['jobs']['evidence']['steps'][0]['name'])
        self.assertIn('mark_changes(api)', (SETUP/'security/review_queue.py').read_text(encoding='utf-8').split('def main():')[1].split('def receipt')[0])

    ##################################################################################################################################################
    # test_switchメソッド
    # 有効化は保護の確認後だけ、停止は保護が崩れていても行う。
    ##################################################################################################################################################
    def test_switch(self):
        from unittest.mock import Mock
        settings = {'github': {'owner': 'fixture', 'repo': 'Linux', 'token': 'test'}}
        for enabled in (True, False):
            api = Mock(side_effect=[{}, None, None, {'value': str(enabled).lower()}])
            with patch.object(github_rules, 'verify_operations') as verify:
                github_rules.switch(settings, enabled, api)
                self.assertEqual(int(enabled), verify.call_count)
            self.assertEqual('/repos/fixture/Linux/actions/variables/LINUX_AI_ENABLED', api.call_args.args[0])
            self.assertEqual('/repos/fixture/Linux/actions/workflows/security-review.yml/dispatches', api.call_args_list[2].args[0])
            self.assertEqual({'ref': 'main'}, api.call_args_list[2].kwargs['data'])
            self.assertEqual('PATCH', api.call_args_list[1].kwargs['method'])
            self.assertEqual(str(enabled).lower(), api.call_args_list[1].kwargs['data']['value'])
        with patch.object(github_rules, 'verify_operations', side_effect=ValueError()), self.assertRaises(ValueError):
            github_rules.switch(settings, True, Mock())
        with self.assertRaises(ValueError):
            github_rules.switch(settings, False, Mock(return_value={'value': 'true'}))

    ##################################################################################################################################################
    # test_release_proofメソッド
    # jarと添付文の同時差替え、別branch、mainにない履歴を拒否する。
    ##################################################################################################################################################
    def test_release_proof(self):
        from game.minecraft import minecraft_artifacts as artifacts
        job = dict(name='GreetMate-' + SHA + '-' + 'b' * 64, conclusion='success')
        run = dict(id=5, head_sha=SHA, head_branch='main', path='.github/workflows/build-release.yml', event='push', head_repository={'full_name':'fixture/Linux'}, status='completed', conclusion='success')
        for branch, digest, status, ok in [('main', 'b','ahead', True), ('main','c','ahead',False), ('other','b','ahead',False), ('main','b','diverged',False)]:
            replies = [{'workflow_runs':[dict(run,head_branch=branch)]}, {'jobs':[job]}, {'status':status}]
            with patch.object(artifacts, 'github_api', side_effect=replies):
                if ok:
                    artifacts.verify_build('/repos/fixture/Linux', '', SHA, digest*64)
                else:
                    with self.assertRaises(artifacts.SetupError):
                        artifacts.verify_build('/repos/fixture/Linux', '', SHA, digest*64)
        source = (SETUP/'game/minecraft/minecraft_artifacts.py').read_text(encoding='utf-8')
        self.assertLess(source.index('    verify_build(base,'), source.index("private_write(folder / 'greetmate.jar'"))
        workflow = yaml.safe_load((ROOT/'.github/workflows/build-release.yml').read_text(encoding='utf-8'))
        self.assertIn('needs.build.outputs.receipt', workflow['jobs']['receipt']['name'])
        self.assertIn('GITHUB_OUTPUT', next(step['run'] for step in workflow['jobs']['build']['steps'] if step.get('id') == 'record'))

    ##################################################################################################################################################
    # test_rebuild_proofメソッド
    # 期限切れと100件超過では同じソースだけを再ビルドし、失敗時に取り込まない。
    ##################################################################################################################################################
    def test_rebuild_proof(self):
        from game.minecraft import minecraft_artifacts as artifacts
        base = '/repos/fixture/Linux'
        job = dict(name='GreetMate-' + SHA + '-' + 'b' * 64, conclusion='success')
        run = dict(
            id=9, head_sha=SHA, head_branch='main', path='.github/workflows/build-release.yml', event='workflow_dispatch',
            head_repository={'full_name': 'fixture/Linux'}, status='completed', conclusion='success'
        )
        workflow = yaml.safe_load((ROOT/'.github/workflows/build-release.yml').read_text(encoding='utf-8'))
        self.assertIs(workflow[True]['workflow_dispatch']['inputs']['verify_only']['default'], False)
        steps = workflow['jobs']['build']['steps']
        for part in ('gh release view', 'action-gh-release'):
            self.assertEqual('${{ !inputs.verify_only }}', next(step for step in steps if part in str(step))['if'])
        self.assertTrue(any('project.build.outputTimestamp' in step.get('run', '') for step in steps))
        for mode in ('expired', 'deleted', 'overflow', 'changed', 'wrong-run', 'failed', 'mismatch', 'diverged', 'upgrade'):
            runs = [dict(run, conclusion='failure')] * (100 if mode == 'overflow' else 0)
            replies = [
                {'workflow_runs': runs}, {'sha': SHA}, [dict(type='dir', name='greetmate', sha='c'*40 if mode == 'changed' else SHA)],
                {'workflow_run_id': 9}, dict(run, status='in_progress'),
                dict(run, head_sha='d'*40 if mode == 'wrong-run' else SHA, conclusion='failure' if mode == 'failed' else 'success'),
                {'jobs': [dict(job, name='other') if mode == 'mismatch' else job]}, {'status': 'diverged' if mode == 'diverged' else 'identical'}
            ]
            if mode == 'deleted':
                runs.append(run)
                replies.insert(1, artifacts.urllib.error.HTTPError('fixture', 410, 'gone', {}, None))
            with self.subTest(mode=mode), patch.object(artifacts, 'github_api', side_effect=replies) as api, patch.object(artifacts.time, 'sleep'):
                if mode in ('expired', 'deleted', 'overflow'):
                    artifacts.verify_build(base, 'fixture', SHA, 'b'*64, rebuild=True)
                    self.assertIn('/actions/runs/9/jobs?', api.call_args_list[-2].args[0])
                else:
                    with self.assertRaises(artifacts.SetupError):
                        artifacts.verify_build(base, 'fixture', SHA, 'b'*64, rebuild=mode != 'upgrade')
                calls = [c for c in api.call_args_list if c.kwargs.get('method') == 'POST']
                self.assertEqual(0 if mode in ('changed', 'upgrade') else 1, len(calls))
                if calls:
                    self.assertEqual(base + '/actions/workflows/build-release.yml/dispatches', calls[0].args[0])
                    self.assertEqual({'ref': 'main', 'inputs': {'verify_only': 'true', 'deploy_to_servers': 'false'}}, calls[0].kwargs['data'])
        self.assertIn('rebuild=revision is None', (SETUP/'game/minecraft/minecraft_artifacts.py').read_text(encoding='utf-8'))

    ##################################################################################################################################################
    # test_csv_git_and_badgeメソッド
    # 既存の専用鍵でCSVだけを登録し、不足や過去の成功を拒否する。
    ##################################################################################################################################################
    def test_csv_git_and_badge(self):
        from confirmation.run import confirmation_results as result, confirmation_badge as badge
        from types import SimpleNamespace
        items = [dict(id=key, category='test', requirement='test') for key in ('S07-01','S07-02','S07-03')]
        rows = [dict(id=i['id'], result='OK', at=NOW.strftime('%Y-%m-%dT%H:%M:%SZ'), commit=SHA) for i in items]
        calls = []

        ##############################################################################################################################################
        # run 関数
        # 実際のgitを呼ばず、親と送信先を照合する。
        ##############################################################################################################################################
        def run(args, **kw):
            calls.append(args)
            from confirmation.run.confirmation_weekly_proof import PREFIX
            values = {'log': PREFIX, 'rev-list': SHA + ' ' + SHA, 'remote': 'https://github.com/fixture/Linux.git', 'ls-remote':SHA + '\trefs/heads/test-result', 'ls-tree':'100644 blob ' + SHA + '\tconfirmation-test-result.csv'}
            return SimpleNamespace(stdout=values.get(args[5], SHA).encode())

        with patch('core.automation_runtime.command',side_effect=run), patch('security.deploy_transport.destination'), patch('security.deploy_transport.transport', return_value=('linux-deploy-ed25519 StrictHostKeyChecking=yes', 'git@github.com:fixture/Linux.git')):
            api = result.git_client({'github':dict(repo='Linux',owner='fixture')})
            data = result.publish(rows, items, api)
            self.assertEqual(SHA + ':refs/heads/test-result', calls[-1][-1])
            self.assertNotIn('--force', calls[-1])
            self.assertIn('linux-deploy-ed25519', calls[-1][4])
            self.assertIn('StrictHostKeyChecking=yes', calls[-1][4])
            self.assertEqual('git@github.com:fixture/Linux.git', calls[-1][-2])
            self.assertIn('-p', calls[-5])
            self.assertIn('log', calls[-4])
            self.assertIn('rev-list', calls[-3])
            self.assertIn('ls-tree', calls[-2])
            self.assertFalse(any('main' in a for args in calls for a in args))
            sent = len(calls)
            for ref, revision in (('main', SHA), ('test-result', 'f' * 40 if SHA != 'f' * 40 else 'a' * 40)):
                with self.assertRaises(result.SetupError):
                    api('POST', '/git/refs', dict(ref='refs/heads/' + ref, sha=revision))
            self.assertEqual(len(calls), sent)
        self.assertTrue(badge.check(data, NOW.astimezone(timezone(timedelta(hours=9))), items))
        self.assertFalse(badge.check(data, NOW+timedelta(days=10), items))
        self.assertFalse(badge.check(data.replace(b'OK',b'NG'), NOW, items))
        self.assertFalse(badge.check(data, NOW, items[:-1]))
        from confirmation.run import confirmation_weekly_proof as proof, confirmation_suite as suite
        from network import weekly_monitor
        body = suite.CATALOG.read_bytes()
        items = suite.catalog()
        rows = [dict(id=i['id'], result='OK', at=NOW.strftime('%Y-%m-%dT%H:%M:%SZ'), commit=SHA) for i in items]
        for music in (True, False):
            for row in rows:
                if row['id'] in proof.MUSIC_ITEMS:
                    row['result'] = 'OK' if music else '対象なし'
            raw = result.csv_bytes(rows, items)
            snapshot = dict(at=int(NOW.timestamp()), catalog=proof.digest(body), commit=SHA, csv=proof.digest(raw), music=music, content=raw.decode())
            self.assertTrue(proof.verify(proof.parse(proof.message(snapshot)), raw, body))
            self.assertFalse(proof.verify(dict(snapshot, music=not music), raw, body))
            for attempt in range(2):
                from unittest.mock import Mock
                api = Mock(side_effect=[None, {'sha': 'blob'}, {'sha': 'tree'}, {'sha': 'commit'}, {}])
                self.assertEqual(raw, result.publish(None, None, api, weekly=snapshot))
                self.assertEqual(proof.message(snapshot), api.call_args_list[3].args[2]['message'])
            commit = dict(author=proof.AUTHOR, committer=proof.AUTHOR, message=proof.message(snapshot))
            replies = [['ref'], [json.dumps(dict(sha='c' * 40, commit=commit))], [SHA]]
            with patch.object(weekly_monitor, 'query', side_effect=replies), patch.object(weekly_monitor, 'content', side_effect=[raw, body, raw]):
                self.assertTrue(weekly_monitor.live_badge(NOW.timestamp()))
            if not music:
                for change in (dict(commit='f'*40), dict(at=(NOW-timedelta(hours=1)).strftime('%Y-%m-%dT%H:%M:%SZ')), dict(result='OK')):
                    altered = [dict(row, **change) if row['id'] == 'W07-04' else row for row in rows]
                    other = result.csv_bytes(altered, items)
                    self.assertFalse(proof.verify(dict(snapshot, csv=proof.digest(other)), other, body))
                self.assertFalse(badge.check(raw, NOW, items))
                with patch.object(weekly_monitor, 'succeeded', return_value=False):
                    self.assertFalse(badge.check(raw, NOW, items, body))


######################################################################################################################################################
# MergeReviewクラス
# GitHubの検査結果、受付記録、ラベルと経過時間を模擬する。
######################################################################################################################################################
class MergeReview(unittest.TestCase):
    ##################################################################################################################################################
    # setUpメソッド
    # 同じ所有者のmain向けPRと2種類の投稿者を用意する。
    ##################################################################################################################################################
    def setUp(self):
        self.now = datetime(2026, 12, 30, 16, 30, tzinfo=timezone.utc)
        self.bot = dict(id=41898282, type='Bot', login='github-actions[bot]')
        self.owner = dict(id=10, type='User', login='owner')
        self.repo = dict(id=11, owner=self.owner)
        self.sha = 'a' * 40
        self.pr = dict(
            state='open', draft=False, user=self.owner, number=3, changed_files=1,
            head=dict(sha=self.sha, repo=self.repo, ref='automation/reviewed-versions'),
            base=dict(ref='main', repo=self.repo), labels=[dict(name=queue.HUMAN)]
        )
        self.files = [dict(filename='$(exit 1)', additions=1800, deletions=1200)]
        self.rows = []
        self.issues = []
        self.check = 'success'
        self.calls = []
        env = patch.dict(os.environ, REVIEW_ENABLED='true', GITHUB_EVENT_NAME='schedule', LINUX_MONITOR_DISCORD='test')
        env.start()
        self.addCleanup(env.stop)

    ##################################################################################################################################################
    # postメソッド
    # 通常のコメントと基準時刻を記録する。
    ##################################################################################################################################################
    def post(self, body, user=None, age=timedelta()):
        stamp = (self.now - age).isoformat()
        row = dict(id=len(self.rows) + 1, user=user or self.bot, body=body, created_at=stamp, updated_at=stamp)
        self.rows.append(row)
        return row

    ##################################################################################################################################################
    # apiメソッド
    # 書込みに応じて次の照会結果も更新する。
    ##################################################################################################################################################
    def api(self, path, payload=None, method=None):
        name = path.split('?')[0]
        if name == '/pulls':
            return [self.pr]
        if name == '/pulls/3':
            return self.pr
        if name == '/pulls/3/files':
            return self.files
        if name == '/labels':
            return [dict(name=queue.WAIT), dict(name=queue.DONE)]
        if name == '/issues':
            if payload:
                self.issues.append(dict(payload, number=9, user=self.bot, state='open', labels=[]))
                return self.issues[-1]
            return self.issues
        if name == '/issues/9':
            return self.issues[0]
        if name.endswith('/comments'):
            return self.post(payload['body']) if payload else self.rows
        if name.startswith('/actions/workflows/'):
            index = [file for file, job in queue.GATES].index(name.split('/')[3])
            run = dict(
                head_sha=self.pr['head']['sha'], head_repository=self.repo, status='completed',
                conclusion=self.check, head_branch=self.pr['head']['ref'], event='pull_request',
                pull_requests=[self.pr], run_attempt=2, id=index + 1
            )
            return dict(workflow_runs=[run])
        if name.endswith('/attempts/2/jobs'):
            job = queue.GATES[int(name.split('/')[3]) - 1][1]
            return dict(jobs=[dict(name=job, conclusion='success')], total_count=1)
        if '/labels' in name:
            item = self.pr if name.startswith('/issues/3/') else self.issues[0]
            labels = item['labels']
            if method == 'DELETE':
                labels.remove(dict(name=unquote(name.split('/')[-1])))
            else:
                self.calls.extend(payload['labels'])
                labels.append(dict(name=payload['labels'][0]))
            return labels
        raise AssertionError(path)

    ##################################################################################################################################################
    # scanメソッド
    # 同じPRへの再照会を模擬する。
    ##################################################################################################################################################
    def scan(self):
        queue.reconcile(self.api, self.repo, self.now)

    ##################################################################################################################################################
    # test_resultメソッド
    # 定型、作者、重複、更新前の合否と人の印を確認する。
    ##################################################################################################################################################
    def test_result(self):
        self.post('AIレビュー 合格 ' + self.sha, self.owner)
        self.scan()
        for user, body in (
            (self.owner, 'AIレビュー 合格 ' + 'b' * 40),
            (self.owner, 'AIレビュー 合格 ' + self.sha + '\n'),
            (dict(self.owner, id=8), 'AIレビュー 合格 ' + self.sha)
        ):
            self.post(body, user)
        self.scan()
        self.assertEqual([queue.WAIT], self.calls)
        self.post('AIレビュー 合格 ' + self.sha, self.owner)
        self.scan()
        self.pr['head']['sha'] = 'c' * 40
        self.check = 'failure'
        self.scan()
        self.assertEqual([dict(name=queue.HUMAN)], self.pr['labels'])
        self.check = 'success'
        self.scan()
        self.post('AIレビュー 要修正 ' + 'c' * 40, self.owner)
        self.scan()
        self.assertEqual([queue.WAIT, queue.DONE] * 2, self.calls)
        self.assertEqual([2, 2, 2], queue.usage(self.api, self.now))
        self.post('AIレビュー 合格 ' + 'c' * 40, self.owner)
        self.scan()
        self.assertEqual([dict(name=queue.HUMAN)], self.pr['labels'])

    ##################################################################################################################################################
    # test_rejectedメソッド
    # 必須検査前、対象外のPR、停止中と一覧取得失敗では発行しない。
    ##################################################################################################################################################
    def test_rejected(self):
        for change in (
            dict(user=dict(self.owner, id=50)), dict(user=dict(self.owner, type='Bot', login='dependabot[bot]')),
            dict(head=dict(self.pr['head'], repo=dict(id=80))), dict(draft=True),
            dict(base=dict(self.pr['base'], ref='other')), dict(state='closed')
        ):
            with patch.dict(self.pr, change):
                self.scan()
        with patch.dict(os.environ, REVIEW_ENABLED='false'):
            queue.reconcile(None, None, self.now)
        with self.assertRaises(OSError):
            queue.reconcile(Mock(side_effect=OSError()), self.repo, self.now)
        self.check = 'failure'
        self.scan()
        self.assertFalse(self.rows)
        self.assertFalse(self.calls)

    ##################################################################################################################################################
    # test_sizeメソッド
    # 追加と削除の境界、生成済みの資材とバイナリを区別する。
    ##################################################################################################################################################
    def test_size(self):
        self.files.append(dict(filename='image.png', additions=0, deletions=0))
        for path in queue.GENERATED:
            self.files.append(dict(filename=path, additions=3001, deletions=3001))
        self.assertEqual(1, queue.weight(self.files))
        self.files[0]['deletions'] += 1
        self.assertEqual(2, queue.weight(self.files))
        self.pr['changed_files'] = len(self.files)
        self.scan()
        self.assertEqual([2, 2, 2], queue.usage(self.api, self.now))

    ##################################################################################################################################################
    # test_limitsメソッド
    # 日本時間の日付変更と7日経過で、保留した依頼だけを再開する。
    ##################################################################################################################################################
    def test_limits(self):
        order = 'AI依頼 ' + 'd' * 40 + ' 1'
        for _ in range(queue.REVIEW_DAY):
            self.post(order)
        self.scan()
        self.assertFalse(self.calls)
        self.now += timedelta(hours=23)
        notice = patch('security.component_notice.notify')
        notice.start()
        self.addCleanup(notice.stop)
        self.assertEqual([0, queue.REVIEW_DAY, 0], queue.usage(self.api, self.now))
        for _ in range(queue.REVIEW_WEEK - queue.REVIEW_DAY):
            self.post(order, age=timedelta(days=2))
        self.scan()
        self.assertFalse(self.calls)
        self.now += timedelta(days=5)
        self.scan()
        self.assertEqual([queue.WAIT], self.calls)

    ##################################################################################################################################################
    # test_incompleteメソッド
    # 欠けた検査記録や不完全な差分からは開始しない。
    ##################################################################################################################################################
    def test_incomplete(self):
        with patch.dict(self.pr, changed_files=2), self.assertRaises(ValueError):
            self.scan()
        self.assertFalse(self.calls)
        with patch.object(queue, 'current', return_value=False):
            self.scan()
        self.assertFalse(self.calls)

    ##################################################################################################################################################
    # test_directメソッド
    # 直接変更の票でも対象commitと投稿者を照合する。
    ##################################################################################################################################################
    def test_direct(self):
        self.pr['draft'] = True
        self.api('/issues', dict(title='main ' + self.sha, body=queue.DIRECT + '\n' + 'b' * 40))
        with patch.object(queue, 'direct_weight', return_value=1):
            with patch.dict(self.issues[0], user=self.owner):
                self.scan()
            self.assertFalse(self.calls)
            self.scan()
            self.post('AIレビュー 合格 ' + self.sha, self.owner)
            self.scan()
        self.assertEqual([queue.WAIT, queue.DONE], self.calls)

    ##################################################################################################################################################
    # test_alertメソッド
    # 通知済みの同じ依頼には再送しない。
    ##################################################################################################################################################
    def test_alert(self):
        self.scan()
        with patch('security.component_notice.notify') as notify:
            self.now += timedelta(minutes=119)
            self.scan()
            notify.assert_not_called()
            self.now += timedelta(minutes=1)
            self.scan()
            self.scan()
            notify.assert_called_once()

    ##################################################################################################################################################
    # test_publicationメソッド
    # 監視記録、時限公開、停止と同一ファイルへの混入を照合する。
    ##################################################################################################################################################
    def test_publication(self):
        first = b'  replicas: 0\n'
        last = b'  replicas: 1\n'
        opened = dict(mode='test', opened_at=self.now.isoformat(), close_at=(self.now + timedelta(minutes=15)).isoformat())
        record = (json.dumps(opened, indent=2) + '\n').encode()
        files = {queue.DEPLOY: (first, last), queue.MONITOR: (b'', record)}
        self.assertTrue(queue.publication(files, False))
        self.assertFalse(queue.publication(dict(files, extra=(b'', b'')), False))
        files[queue.DEPLOY] = (first, last + b'  extra: true\n')
        self.assertFalse(queue.publication(files, False))
        self.assertTrue(queue.publication({queue.DEPLOY: (last, first)}, True))
        self.assertFalse(queue.publication({queue.DEPLOY: (first, last)}, True))
        diff = b'3000\t0\ta\0-\t-\timage\0' + b'99\t0\t' + queue.MONITOR.encode() + b'\0'
        with patch.object(queue, 'git', return_value=diff):
            self.assertEqual(1, queue.direct_weight(None, 'before', 'after'))

    ##################################################################################################################################################
    # test_pushメソッド
    # 直接pushの生成物だけを除き、混在と再試行は1件にまとめる。
    ##################################################################################################################################################
    def test_push(self):
        data = dict(before='b' * 40, after=self.sha, forced=False, deleted=False)
        with patch.object(queue, 'merged', return_value=False), patch.object(queue, 'isolated_generation') as generated:
            generated.return_value = True
            queue.inspect_push(self.api, self.repo, data)
            self.assertFalse(self.issues)
            generated.return_value = False
            for _ in range(2):
                queue.inspect_push(self.api, self.repo, data)
            self.assertEqual(1, len(self.issues))
            self.assertEqual((data['before'], self.sha), queue.direct_range(self.issues[0]))
        with patch.object(queue, 'merged', return_value=True), patch.object(queue, 'isolated_generation') as generated:
            queue.inspect_push(self.api, self.repo, data)
            generated.assert_not_called()

    ##################################################################################################################################################
    # test_lost_responseメソッド
    # ラベルの書込み応答が失われても受付を二重に数えない。
    ##################################################################################################################################################
    def test_lost_response(self):
        original = queue.display
        calls = []

        ##############################################################################################################################################
        # response 関数
        # 付与が成功した後に通信が切れる。
        ##############################################################################################################################################
        def response(api, item, target):
            original(api, item, target)
            if target == queue.WAIT:
                calls.append(target)
                raise OSError()

        with patch.object(queue, 'display', response), self.assertRaises(OSError):
            self.scan()
        self.scan()
        self.assertEqual([queue.WAIT], calls)
        self.assertEqual([queue.WAIT], self.calls)
        self.assertEqual([1, 1, 1], queue.usage(self.api, self.now))

    ##################################################################################################################################################
    # test_remainingメソッド
    # 残り1回で大きな差分を渡さず、偽の受付記録を数えない。
    ##################################################################################################################################################
    def test_remaining(self):
        body = 'AI依頼 ' + 'd' * 40 + ' 1'
        self.post(body, self.owner)
        for _ in range(queue.REVIEW_DAY - 1):
            self.post(body)
        self.files[0]['deletions'] += 1
        self.scan()
        self.assertFalse(self.calls)
        self.assertEqual([queue.REVIEW_DAY - 1] * 3, queue.usage(self.api, self.now))
        self.assertTrue(self.rows[-1]['body'].startswith('AI待機 '))

    ##################################################################################################################################################
    # test_gateメソッド
    # 異なるcommit、失敗した検査と不明な試行は通さない。
    ##################################################################################################################################################
    def test_gate(self):
        run = self.api('/actions/workflows/validate.yml/runs')['workflow_runs'][0]
        for change in (dict(head_sha='f' * 40), dict(pull_requests=[]), dict(head_repository=dict(id=0))):
            api = Mock(return_value=dict(workflow_runs=[dict(run, **change)]))
            self.assertFalse(queue.passed(api, self.pr, self.repo))
        jobs = dict(total_count=1, jobs=[dict(name=queue.GATES[0][1], conclusion='skipped')])
        self.assertFalse(queue.passed(Mock(side_effect=[dict(workflow_runs=[run]), jobs]), self.pr, self.repo))

    ##################################################################################################################################################
    # test_generated_historyメソッド
    # 停止commitの履歴に余計な変更が混ざれば除外しない。
    ##################################################################################################################################################
    def test_generated_history(self):
        parent = 'b' * 40
        history = (self.sha + ' ' + parent + '\n').encode()
        meta = b':100644 100644 ' + b'a' * 40 + b' ' + b'b' * 40 + b' M\0'
        change = meta + queue.DEPLOY.encode() + b'\0'
        files = [b'  replicas: 1\n', b'  replicas: 0\n']
        for extra in (b'', meta + b'.github/test.yml\0'):
            responses = [history, parent.encode(), b'chore: close public access\n', change + extra, *files]
            with patch.object(queue, 'git', side_effect=responses):
                self.assertEqual(not extra, queue.generated(parent, self.sha, self.repo))
        side, older = 'c' * 40, 'd' * 40
        history = f'{self.sha} {parent} {side}\n{side} {older}\n'.encode()
        close = b'chore: close public access'
        for title, ancestor, accepted in ((close, older, True), (close, parent, False), (b'other', older, False)):
            responses = [history, parent.encode(), close, b'', title, ancestor.encode(), change, *files]
            with patch.object(queue, 'git', side_effect=responses):
                self.assertEqual(accepted, queue.generated(parent, self.sha, self.repo))

    ##################################################################################################################################################
    # test_hourlyメソッド
    # 必須検査名、全体停止と実行時の権限を照合する。
    ##################################################################################################################################################
    def test_hourly(self):
        self.assertEqual(('PR Java', 'PR infrastructure'), tuple(name for _, name in queue.GATES))
        workflow = yaml.safe_load((ROOT / '.github/workflows/security-review.yml').read_bytes())
        self.assertIn('workflow_dispatch', workflow[True])
        self.assertIn('AI review off', workflow['run-name'])
        self.assertIn('AI_REVIEW_ENABLED', str(workflow))
        self.assertEqual('read', workflow['permissions']['pull-requests'])
        self.assertEqual('write', workflow['permissions']['issues'])
        self.assertIn('github.event.before', workflow['jobs']['changes']['steps'][0]['with']['ref'])

    ##################################################################################################################################################
    # test_recent_boundaryメソッド
    # 日本時間の午前0時をまたいでも5時間が過ぎるまで枠を戻さない。
    ##################################################################################################################################################
    def test_recent_boundary(self):
        self.assertEqual((12, 40, 6), (queue.REVIEW_DAY, queue.REVIEW_WEEK, queue.REVIEW_5H))
        body = 'AI依頼 ' + 'd' * 40 + ' 1'
        for _ in range(queue.REVIEW_5H - 1):
            self.post(body, age=timedelta(hours=5) - timedelta(seconds=1))
        self.files[0]['additions'] += 1
        self.scan()
        self.assertFalse(self.calls)
        self.assertEqual([0, queue.REVIEW_5H - 1, queue.REVIEW_5H - 1], queue.usage(self.api, self.now))
        self.now += timedelta(seconds=1)
        self.scan()
        self.assertEqual([queue.WAIT], self.calls)
        self.assertEqual([2, queue.REVIEW_5H + 1, 2], queue.usage(self.api, self.now))

    ##################################################################################################################################################
    # test_combined_limitsメソッド
    # 短時間の枠が戻っても当日または直近7日の上限を超えない。
    ##################################################################################################################################################
    def test_combined_limits(self):
        self.now += timedelta(hours=8)
        body = 'AI依頼 ' + 'd' * 40 + ' 1'
        for _ in range(queue.REVIEW_DAY):
            self.post(body, age=timedelta(hours=5))
        self.scan()
        self.assertFalse(self.calls)
        self.assertEqual([queue.REVIEW_DAY, queue.REVIEW_DAY, 0], queue.usage(self.api, self.now))
        self.rows.clear()
        for _ in range(queue.REVIEW_WEEK - 1):
            self.post(body, age=timedelta(days=6))
        self.files[0]['deletions'] += 1
        self.scan()
        self.assertFalse(self.calls)
        self.assertEqual([0, queue.REVIEW_WEEK - 1, 0], queue.usage(self.api, self.now))

    ##################################################################################################################################################
    # test_two_waitsメソッド
    # 上限待ちと依頼後の結果待ちを分け、各段階で一度だけ知らせる。
    ##################################################################################################################################################
    def test_two_waits(self):
        for _ in range(queue.REVIEW_5H):
            self.post('AI依頼 ' + 'b' * 40 + ' 1')
        notice = patch('security.component_notice.notify')
        notify = notice.start()
        self.addCleanup(notice.stop)

        ##############################################################################################################################################
        # messages 関数
        # Discordへ渡す通知文だけを取り出す。
        ##############################################################################################################################################
        def messages():
            return [call.args[0] for call in notify.call_args_list]
        self.scan()
        self.now += timedelta(minutes=119)
        self.scan()
        self.assertEqual([], messages())
        self.now += timedelta(minutes=1)
        self.scan()
        self.scan()
        self.assertFalse(self.calls)
        self.assertEqual(1, len(messages()))
        self.assertIn('上限のため待機中（自動で再開）', messages()[0])
        self.now += timedelta(hours=3)
        self.scan()
        self.scan()
        self.assertEqual([queue.WAIT], self.calls)
        self.assertEqual(1, len(messages()))
        self.now += timedelta(hours=2)
        self.scan()
        self.scan()
        self.assertEqual(2, len(messages()))
        self.assertIn('結果が未着', messages()[1])

    ##################################################################################################################################################
    # test_push_environmentメソッド
    # push時の実行には通知先を渡さず、照合用の子には探索パスだけを渡す。
    ##################################################################################################################################################
    def test_push_environment(self):
        workflow = yaml.safe_load((ROOT / '.github/workflows/security-review.yml').read_bytes())
        job = workflow['jobs']['changes']
        self.assertNotIn('env', workflow)
        self.assertNotIn('env', job)
        self.assertIn("github.event_name == 'push'", job['if'])
        self.assertNotIn('secrets', str(job))
        self.assertNotIn('DISCORD', str(job))
        scheduled = workflow['jobs']['review']
        self.assertIn("github.event_name == 'schedule'", scheduled['if'])
        self.assertIn('LINUX_MONITOR_DISCORD', str(scheduled))
        push = [step for step in job['steps'] if 'env' in step]
        self.assertEqual(1, len(push))
        self.assertEqual({'AI_ENABLED', 'REVIEW_ENABLED', 'GH_TOKEN'}, set(push[0]['env']))
        self.assertEqual('${{ github.token }}', push[0]['env']['GH_TOKEN'])
        self.assertNotIn('LINUX_MONITOR_DISCORD', str(push))
        with patch.dict(os.environ, GH_TOKEN='fixture', EXTRA_SECRET='fixture'), patch.object(subprocess, 'run') as run:
            run.return_value = subprocess.CompletedProcess([], 0, stdout=b'1')
            self.assertTrue(queue.isolated_generation('b' * 40, self.sha, self.repo))
            args, options = run.call_args
            self.assertEqual({'PATH': os.defpath}, options['env'])
            self.assertNotIn('fixture', repr(run.call_args))
            self.assertEqual([sys.executable, '-I', '-B', str(Path(queue.__file__).resolve()), '--generated'], args[0])
            self.assertNotIn('shell', options)
            run.return_value = subprocess.CompletedProcess([], 1, stdout=b'1')
            self.assertFalse(queue.isolated_generation('b' * 40, self.sha, self.repo))
            run.side_effect = subprocess.TimeoutExpired(args[0], 180)
            self.assertFalse(queue.isolated_generation('b' * 40, self.sha, self.repo))

    ##################################################################################################################################################
    # test_generation_inputメソッド
    # 不正な履歴とファイル名がGit引数や生成先に届かないことを確認する。
    ##################################################################################################################################################
    def test_generation_input(self):
        before = 'b' * 40
        history = (self.sha + ' ' + before + '\n').encode()
        meta = b':100644 100644 ' + b'a' * 40 + b' ' + b'b' * 40 + b' M\0'
        with patch.object(queue, 'git') as git, patch.object(queue, 'rendered') as render:
            self.assertFalse(queue.generated('--help', self.sha, self.repo))
            self.assertFalse(queue.generated(before, self.sha, dict(owner=dict(login='../other'))))
            git.assert_not_called()
            rows = meta + b'platforms/kubernetes/../../$(exit 1)\0'
            git.side_effect = [history, before.encode(), b'chore(settings): render approved environment', rows]
            self.assertFalse(queue.generated(before, self.sha, self.repo))
            self.assertNotIn('exit 1', repr(git.call_args_list))
            render.assert_not_called()
        with patch.object(subprocess, 'run') as command, self.assertRaises(ValueError):
            queue.rendered({queue.APPS + 'monitoring/values.yml': (b'', b'loadBalancerIP: "$(exit 1)"')}, self.repo)
        command.assert_not_called()
