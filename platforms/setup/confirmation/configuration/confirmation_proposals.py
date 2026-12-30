######################################################################################################################################################
# ファイル   : confirmation_proposals.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""今回のworkflow・artifact・PRの実応答を読み、提案の重複と検査結果を照合する。"""
import base64
import datetime
import hashlib
import json
import re
import time
import uuid

from core.automation_runtime import private_write
from security.ssh_keys import SetupError
from confirmation.recovery.confirmation_operations import private_json
from versions.version_health import github


######################################################################################################################################################
# latest 関数
# 完了した実workflowと専用branchのPRを読み、打切りを成功にしない。
######################################################################################################################################################
def latest(settings, allow_empty=False):
    runs = github(settings, '/actions/workflows/version-proposal.yml/runs?status=completed&per_page=1')['workflow_runs']
    pulls = github(settings, '/pulls?state=open&head=' + settings['github']['owner'] + ':automation/reviewed-versions&per_page=100')
    if len(pulls) >= 100 or len(pulls) > 1 or (not pulls and not allow_empty) or not runs:
        raise SetupError('今回の提案PRを一意に確認できません')
    run, pull = runs[0], pulls[0] if pulls else None
    from bootstrap.automation_gate import deferred
    if deferred(run):
        raise SetupError('準備中の見送りは提案の成功ではありません')
    if pull is None:
        if run['conclusion'] != 'success' or run.get('head_branch') != 'main':
            raise SetupError('提案の終了状態またはbranchが違います')
        return run, None
    if run['conclusion'] != 'success' or pull['head']['ref'] != 'automation/reviewed-versions' or pull['base']['ref'] != 'main':
        raise SetupError('提案の終了状態またはbranchが違います')
    if pull['head']['repo']['full_name'] != settings['github']['owner'] + '/' + settings['github']['repo']:
        raise SetupError('提案の取得元が違います')
    return run, pull


######################################################################################################################################################
# artifact 関数
# 実行IDに属する公開結果だけを容量制限付きで読み、展開せずに判定する。
######################################################################################################################################################
def artifact(settings, run, allow_empty=False):
    number = int(run['id'])
    attempt = int(run['run_attempt'])
    if run['head_branch'] != 'main' or run['conclusion'] != 'success' or not re.fullmatch('[0-9a-f]{40}', run['head_sha']):
        raise SetupError('mainの提案が完了していません')
    data = github(settings, f'/actions/runs/{number}/artifacts?per_page=100')
    if data['total_count'] != len(data['artifacts']):
        raise SetupError('artifactの一覧が不完全です')
    prefix = f'proposal-proof-{attempt}-'
    matches = [item for item in data['artifacts'] if item['name'].startswith(prefix)]
    if len(matches) != 1 or matches[0]['expired'] or matches[0]['workflow_run']['id'] != number or matches[0]['workflow_run']['head_sha'] != run['head_sha']:
        raise SetupError('今回の提案結果がありません')
    match = re.fullmatch(prefix + '([1-9][0-9]*)-([0-9a-f]{64})', matches[0]['name'])
    if not match:
        raise SetupError('提案の照合記録が不正です')
    check = github(settings, '/check-runs/' + match[1])
    if (
        check['id'] != int(match[1]) or check['external_id'] != f'{number}/{attempt}' or check['head_sha'] != run['head_sha']
        or check['app']['slug'] != 'github-actions' or check['name'] != 'Version proposal report'
        or check['status'] != 'completed' or check['conclusion'] != 'success'
    ):
        raise SetupError('提案の実行元が違います')
    text = check['output']['text']
    if len(text) > 65535 or hashlib.sha256(text.encode()).hexdigest() != match[2]:
        raise SetupError('公開された提案結果が変わっています')
    result = json.loads(text)
    if result['run'] != number or result['attempt'] != attempt or result['commit'] != run['head_sha']:
        raise SetupError('提案の実行IDまたはcommitが違います')
    checks = result['checks']
    from validate.check_release import checks as required_checks
    required = {row[0] for row in required_checks()}
    if len(checks) != len(required) or {row['check'] for row in checks} != required or any(row['exit'] != 0 or row.get('skipped', 0) for row in checks):
        raise SetupError('提案の検査が成功していません')
    if not result['components'] or (not allow_empty and not any(row['status'] == 'candidate' for row in result['components'])):
        raise SetupError('更新候補がありません')
    if not re.fullmatch('[0-9a-f]{64}', result['fingerprint']):
        raise SetupError('提案の識別子が不正です')
    return result


######################################################################################################################################################
# begin 関数
# 提案の前に現在のworkflowを記録し、前回の成功を今回へ流用させない。
######################################################################################################################################################
def begin(settings, state):
    path = state / 'confirmation-proposal.json'
    if path.exists() or path.is_symlink():
        raise SetupError('提案の確認が既に開始されています')
    runs = github(settings, '/actions/workflows/version-proposal.yml/runs?per_page=1')['workflow_runs']
    commit = github(settings, '/commits/main')['sha']
    private_write(path, json.dumps({'schema': 1, 'test_run': 'test-' + uuid.uuid4().hex, 'commit': commit, 'started': time.time(), 'prior': runs[0]['id'] if runs else None, 'observed': []}))


######################################################################################################################################################
# observe 関数
# 実行時刻とPRの版を照合し、二度の同じ候補でPRが増えないことを確認する。
######################################################################################################################################################
def observe(settings, state, filename='confirmation-proposal.json'):
    if filename not in ('confirmation-proposal.json', 'confirmation-proposal-auto.json'):
        raise SetupError('提案記録の名前が違います')
    path = state / filename
    start = private_json(path)
    if start.get('schema') != 1 or not re.fullmatch('test-[a-f0-9]{32}', start.get('test_run', '')) or not re.fullmatch('[a-f0-9]{40}', start.get('commit', '')):
        raise SetupError('提案試験の開始記録が不正です')
    run, pull = latest(settings, allow_empty=True)
    created = datetime.datetime.fromisoformat(run['created_at'].replace('Z', '+00:00')).timestamp()
    if run['id'] == start['prior'] or created < start['started'] or run['head_sha'] != start['commit']:
        raise SetupError('開始前の提案実行です')
    proposal = artifact(settings, run, allow_empty=True)
    if not any(row['status'] == 'candidate' for row in proposal['components']):
        held = any(row['status'] != 'unchanged' or row.get('held_family') for row in proposal['components'])
        return {key: {'status': '未確認' if held else '対象なし', 'reason': '公式情報の保留があります' if held else '今回の実提案で更新候補はありません'} for key in ('O06-01', 'O06-02')}
    if pull is None:
        raise SetupError('候補に対応するPRがありません')
    fingerprint = proposal['fingerprint']
    content = github(settings, '/contents/platforms/settings/versions.lock.json?ref=' + pull['head']['sha'])
    lock = json.loads(base64.b64decode(content['content']))
    from versions.version_proposal import fingerprint as lock_fingerprint
    if lock.get('proposal', {}).get('fingerprint') != fingerprint or lock_fingerprint(lock) != fingerprint:
        raise SetupError('提案PRと公開結果の版が違います')
    held = sum(row['status'].startswith('held') or row['status'] == 'group-review-required' or bool(row.get('held_family')) for row in proposal['components'])
    if held and (state / 'confirmation-proposal-review.json').exists():
        verify_review(private_json(state / 'confirmation-proposal-review.json'), proposal)
        held = 0
    result = {'O06-01': {'status': '未確認' if held else 'OK', 'reason': ('候補・PRの照合は完了。公式情報または互換性の保留が' + str(held) + '件あります') if held else '実workflow・全検査・候補・PRを照合', 'evidence': start['test_run']}}
    previous = start['observed']
    repeated = any(item['run'] != run['id'] and item['fingerprint'] == fingerprint and item['pull'] == pull['number'] for item in previous)
    for number in ('O06-02',):
        result[number] = {'status': 'OK' if repeated else '未確認', 'reason': '同じ候補の別実行と同じPRを照合' if repeated else '同じ候補でもう一度提案した結果が必要', 'evidence': start['test_run']}
    if not any(item['run'] == run['id'] for item in previous):
        previous[:] = [{'run': run['id'], 'fingerprint': fingerprint, 'pull': pull['number']}]
        private_write(path, json.dumps(start))
    return result


######################################################################################################################################################
# cleanup 関数
# 正しい提案試験の開始記録だけを回収する。
######################################################################################################################################################
def cleanup(state):
    path = state / 'confirmation-proposal.json'
    if not path.exists() and not path.is_symlink():
        return
    value = private_json(path)
    if value.get('schema') != 1 or not re.fullmatch('test-[a-f0-9]{32}', value.get('test_run', '')):
        raise SetupError('更新試験の記録の所属を確認できません')
    path.unlink()
    if path.exists():
        raise SetupError('更新試験の記録が残っています')


######################################################################################################################################################
# verify_review 関数
# 候補と保留対象を固定し、公式資料の本文と検証値を再取得して照合する。
######################################################################################################################################################
def verify_review(review, proposal):
    from urllib.parse import urlsplit
    from versions.version_sources import fetch
    held = {row['component'] for row in proposal['components'] if row['status'].startswith('held') or row['status'] == 'group-review-required' or row.get('held_family')}
    if review.get('fingerprint') != proposal['fingerprint'] or set(review.get('components', {})) != held:
        raise SetupError('確認資料と今回の候補が違います')
    for value in review['components'].values():
        url = urlsplit(value.get('url', ''))
        allowed = ('docs.papermc.io', 'kubernetes.io', 'docs.github.com', 'nodejs.org', 'playwright.dev', 'docs.npmjs.com')
        if url.scheme != 'https' or url.hostname not in allowed or url.username or url.password or not value.get('reason') or len(value.get('excerpt', '')) < 30:
            raise SetupError('公式資料の根拠が不足しています')
        raw = fetch(value['url'], limit=8 * 1024 * 1024)
        if hashlib.sha256(raw).hexdigest() != value.get('sha256') or value['excerpt'].encode() not in raw:
            raise SetupError('公式資料と確認記録が違います')
