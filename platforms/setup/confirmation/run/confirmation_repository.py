######################################################################################################################################################
# ファイル   : confirmation_repository.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""mainへ取り込んだ注釈変更と取消しを読み取り、同期と配備を照合する。"""
import base64
import copy
import json
import re

import yaml
from apps import resource
from core.automation_runtime import github_api; from core.automation_runtime import private_write
from security.github_rules import CHECKS
from security.ssh_keys import SetupError
from confirmation.recovery.confirmation_operations import private_json





PATH = 'platforms/kubernetes/apps/homepage/homepage-deployment.yml'
ANNOTATION = 'confirmation-test'


######################################################################################################################################################
# annotate 関数
# 元の書式を保ち、Deploymentの注釈一つだけを加える。
######################################################################################################################################################
def annotate(raw, marker):
    documents = list(yaml.safe_load_all(raw))
    value = documents[0] if documents else {}
    if not isinstance(value, dict) or value.get('kind') != 'Deployment' or value.get('metadata', {}).get('name') != 'homepage' or value['metadata'].get('namespace') != 'homepage':
        raise SetupError('注釈試験の対象が違います')
    if ANNOTATION in value['metadata'].get('annotations', {}):
        raise SetupError('別の注釈試験が残っています')
    if not re.fullmatch('test-[a-f0-9]{32}', marker):
        raise SetupError('注釈の識別子が不正です')
    text = raw.decode('utf-8')
    newline = '\r\n' if '\r\n' in text else '\n'
    match = re.search(r'(?m)^metadata:\s*\r?\n', text)
    if not match:
        raise SetupError('注釈の挿入位置を確認できません')
    end = re.search(r'(?m)^\S', text[match.end():])
    stop = match.end() + end.start() if end else len(text)
    metadata = text[match.end():stop]
    if value['metadata'].get('annotations') is not None:
        anchor = re.search(r'(?m)^  annotations:\s*\r?\n', metadata)
        if not anchor:
            raise SetupError('注釈の書式を変更せずに追加できません')
        point = match.end() + anchor.end()
        addition = '    ' + ANNOTATION + ': ' + marker + newline
    else:
        point = match.end()
        addition = '  annotations:' + newline + '    ' + ANNOTATION + ': ' + marker + newline
    updated = (text[:point] + addition + text[point:]).encode()
    expected = copy.deepcopy(documents)
    expected[0]['metadata'].setdefault('annotations', {})[ANNOTATION] = marker
    if list(yaml.safe_load_all(updated)) != expected:
        raise SetupError('注釈以外の変更を拒否しました')
    return updated


######################################################################################################################################################
# prefix 関数
# 現在の設定で管理する取得元だけを対象にする。
######################################################################################################################################################
def prefix(settings):
    value = settings['github']
    if not re.fullmatch('[A-Za-z0-9-]+', value['owner']) or not re.fullmatch('[A-Za-z0-9_.-]+', value['repo']):
        raise SetupError('取得元の指定が不正です')
    return '/repos/' + value['owner'] + '/' + value['repo']


######################################################################################################################################################
# get 関数
# 指定した版の対象ファイルを読み、サイズと形式を確かめる。
######################################################################################################################################################
def get(settings, revision):
    item = github_api(prefix(settings) + '/contents/' + PATH + '?ref=' + revision)
    if item.get('encoding') != 'base64' or not re.fullmatch('[a-f0-9]{40}', item.get('sha', '')):
        raise SetupError('注釈試験の原本を取得できません')
    raw = base64.b64decode(item['content'], validate=False)
    if not raw or len(raw) > 1024 * 1024:
        raise SetupError('注釈試験の原本サイズが不正です')
    return raw


######################################################################################################################################################
# single_change 関数
# 取込版の第1親を直前版と照合し、差分が指定ファイルだけかを確かめる。
######################################################################################################################################################
def single_change(base, current, previous, head):
    try:
        commit = github_api(base + current + '?per_page=100')
    except (OSError, ValueError, SetupError):
        return None
    if not isinstance(commit, dict) or commit.get('sha') != current:
        return None
    parents = commit.get('parents')
    files = commit.get('files')
    if not isinstance(files, list) or not files or len(files) >= 100 or not isinstance(parents, list) or not parents:
        return None
    if not all(isinstance(row, dict) and re.fullmatch('[a-f0-9]{40}', row.get('sha') or '') for row in parents):
        return None
    if [row['sha'] for row in parents] not in ([previous], [previous, head]) or len(files) != 1:
        return False
    entry = files[0]
    if not isinstance(entry, dict) or not entry.get('filename') or not entry.get('status'):
        return None
    return entry['filename'] == PATH and entry['status'] == 'modified'


######################################################################################################################################################
# settled 関数
# 実際の配備で世代の反映と、希望・更新済み・利用可能の台数の一致を確かめる。
######################################################################################################################################################
def settled(target):
    metadata = target.get('metadata') or {}
    status = target.get('status') or {}
    generations = (metadata.get('generation'), status.get('observedGeneration'))
    counts = ((target.get('spec') or {}).get('replicas'), status.get('updatedReplicas'), status.get('availableReplicas'))
    if not metadata.get('uid') or not all(type(value) is int and value > 0 for value in generations + counts):
        return False
    if 'replicas' in status and status['replicas'] != counts[0]:
        return False
    return generations[0] == generations[1] and counts[0] == counts[1] == counts[2]


######################################################################################################################################################
# exercise 関数
# mainへ取り込んだ変更と取消しで、同期先と配備内容を読み直す。
######################################################################################################################################################
def exercise(settings, state, phase):
    if phase != '作り直し前':
        raise SetupError('取得元の変更試験は作り直し前だけです')
    from confirmation.configuration.confirmation_homepage import contains
    result = dict.fromkeys(('O04-01', 'O04-02'))
    status = resource('application', 'homepage', 'argocd')['status']
    history = status.get('history', [])
    if len(history) < 2:
        return result
    current = status['sync']['revision']
    previous = history[-2]['revision']
    if not all(re.fullmatch('[a-f0-9]{40}', key) for key in (current, previous)) or history[-1]['revision'] != current or previous == current:
        return result
    base = prefix(settings) + '/commits/'
    pulls = github_api(base + current + '/pulls')
    merged = [p for p in pulls if p.get('merged_at') and p['base']['ref'] == 'main' and p['merge_commit_sha'] == current]
    if len(merged) != 1:
        return result
    head = merged[0]['head']['sha']
    if not re.fullmatch('[a-f0-9]{40}', head):
        return result
    single = single_change(base, current, previous, head)
    if single is None:
        return result
    # 公開先のPRの先頭版で、保護規則と同じGitHub Actionsの検査だけを数える。
    checks = github_api(base + head + '/check-runs?filter=latest&per_page=100')
    runs = [row for row in checks['check_runs'] if row['name'] in CHECKS and row['head_sha'] == head and row['app']['id'] == 15368]
    failed = any(row['status'] == 'completed' and row.get('conclusion') not in (None, 'success') for row in runs)
    complete = checks['total_count'] == len(checks['check_runs']) and sorted(row['name'] for row in runs) == sorted(CHECKS)
    if not failed and (not complete or any(row['status'] != 'completed' or row.get('conclusion') != 'success' for row in runs)):
        return result
    raw = get(settings, current)
    expected = next(yaml.safe_load_all(raw))
    marker = expected['metadata'].get('annotations', {}).get(ANNOTATION)
    saved = state / 'confirmation-repository-change.json'
    target = resource('deployment', 'homepage', 'homepage')
    if not settled(target) or status.get('health', {}).get('status') == 'Progressing':
        return result
    healthy = status['sync']['status'] == 'Synced' and status['health']['status'] == 'Healthy'
    valid = single and not failed and healthy and contains(target['spec'], expected['spec']) and target['metadata'].get('annotations', {}).get(ANNOTATION) == marker
    if marker:
        if not re.fullmatch('test-[a-f0-9]{32}', marker):
            return result
        result['O04-01'] = valid and annotate(get(settings, previous), marker) == raw
        if result['O04-01']:
            receipt = dict(prefix=prefix(settings), before=previous, revision=current, checks=CHECKS)
            receipt.update(uid=target['metadata']['uid'], generation=target['metadata']['generation'])
            private_write(saved, json.dumps(receipt))
    elif saved.is_file():
        prior = private_json(saved)
        if prior.get('checks') != list(CHECKS) or prior['prefix'] != prefix(settings) or prior.get('generation', 0) <= 0:
            return result
        if not re.fullmatch('[a-f0-9]{40}', prior['before']):
            return result
        if prior['revision'] != previous:
            result['O04-02'] = False
            return result
        result['O04-01'] = True
        result['O04-02'] = valid and prior['uid'] == target['metadata']['uid'] and raw == get(settings, prior['before'])
    return result
