######################################################################################################################################################
# ファイル   : confirmation_homepage.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Homepageの実稼働と登録済みConfigMapを読み取りだけで照合する。"""
import json
import hashlib
import time
from pathlib import Path

import yaml
from apps import kubectl

ROOT = Path(__file__).resolve().parents[4]


######################################################################################################################################################
# contains 関数
# APIが補う既定値を許容し、登録した設定値と配列の構成を厳密に照合する。
######################################################################################################################################################
def contains(actual, expected):
    if isinstance(expected, dict):
        return isinstance(actual, dict) and all(key in actual and contains(actual[key], value) for key, value in expected.items())
    if isinstance(expected, list):
        return isinstance(actual, list) and len(actual) == len(expected) and all(contains(a, b) for a, b in zip(actual, expected))
    return type(actual) is type(expected) and actual == expected


######################################################################################################################################################
# deployed 関数
# 稼働資源、同期先の版、公開ConfigMapの内容を現在の資材と比較する。
######################################################################################################################################################
def deployed():
    from confirmation.run.confirmation_automatic import revision
    root = Path(__file__).resolve().parents[4]
    objects = json.loads(kubectl('-n', 'homepage', 'get', 'pods,services,persistentvolumeclaims,deployments', '-o', 'json').stdout)['items']
    pods = [row for row in objects if row['kind'] == 'Pod']
    services = [row for row in objects if row['kind'] == 'Service']
    volumes = [row for row in objects if row['kind'] == 'PersistentVolumeClaim']
    ready = bool(pods and services and volumes)
    expected_objects = [row for path in sorted((root / 'platforms/kubernetes/apps/homepage').glob('*.yml')) for row in yaml.safe_load_all(path.read_text(encoding='utf8')) if row and row.get('kind') in ('Service', 'PersistentVolumeClaim', 'Deployment')]
    for expected in expected_objects:
        matches = [row for row in objects if row['kind'] == expected['kind'] and row.get('metadata', {}).get('name') == expected['metadata']['name']]
        if len(matches) != 1:
            ready = False
            continue
        actual = matches[0]
        ready = ready and contains(actual.get('spec', {}), expected.get('spec', {}))
        if expected['kind'] == 'Deployment':
            labels = expected['spec']['selector']['matchLabels']
            members = [row for row in pods if all(row.get('metadata', {}).get('labels', {}).get(k) == v for k, v in labels.items())]
            ready = ready and bool(members) and actual.get('status', {}).get('observedGeneration') == actual['metadata'].get('generation') and actual.get('status', {}).get('availableReplicas', 0) == expected['spec'].get('replicas', 1)
            ready = ready and all(contains(row.get('spec', {}), expected['spec']['template']['spec']) for row in members)
        elif expected['kind'] == 'Service':
            ready = ready and actual['spec'].get('selector') == expected['spec'].get('selector') and [(p['port'], p.get('targetPort')) for p in actual['spec']['ports']] == [(p['port'], p.get('targetPort')) for p in expected['spec']['ports']]
    ready = ready and all(row.get('status', {}).get('phase') == 'Bound' for row in volumes)
    ready = ready and all(row.get('status', {}).get('phase') == 'Running' and any(c.get('type') == 'Ready' and c.get('status') == 'True' for c in row.get('status', {}).get('conditions', [])) for row in pods)
    application = json.loads(kubectl('-n', 'argocd', 'get', 'application', 'homepage', '-o', 'json').stdout)
    status = application.get('status', {})
    ready = ready and status.get('sync', {}).get('status') == 'Synced' and status.get('sync', {}).get('revision') == revision() and status.get('health', {}).get('status') == 'Healthy'
    ready = ready and not any(row.get('status') == 'OutOfSync' for row in status.get('resources', []))
    count = 0
    for path in sorted((root / 'platforms/kubernetes/apps/homepage').glob('*.yml')):
        for expected in yaml.safe_load_all(path.read_text(encoding='utf8')):
            if expected and expected.get('kind') == 'ConfigMap':
                actual = json.loads(kubectl('-n', 'homepage', 'get', 'configmap', expected['metadata']['name'], '-o', 'json').stdout)
                ready = ready and all(actual.get(key, {}) == expected.get(key, {}) for key in ('data', 'binaryData'))
                count += 1
    return {'W01-09': bool(ready and count)}


######################################################################################################################################################
# status_view 関数
# 停止操作より新しい状態表示を一時ブラウザーで待ち、画面と取得値を照合する。
######################################################################################################################################################
def status_view(settings, state, expected, since):
    from core.browser_runtime import run_browser
    payload = {'status_only': True, 'url': 'http://' + settings['network']['service_ips']['homepage'], 'expected': expected, 'since': since}
    result = run_browser((ROOT / 'platforms/setup/confirmation/external/confirmation_screen_worker.py').read_text(encoding='utf8'), payload, journal=state / 'confirmation-resources.json')
    return result.get('cleanup') is True and result.get('checks', {}).get('W01-11') is True


######################################################################################################################################################
# transition 関数
# 同じ停止記録の緑・赤・復帰した緑だけを結び付け、古い停止結果を流用しない。
######################################################################################################################################################
def transition(settings, state, action, started, context):
    from confirmation.recovery.confirmation_operations import private_json
    from confirmation.run.confirmation_automatic import revision
    from core.automation_runtime import private_write
    path = state / 'confirmation-homepage-stop.json'
    if action == 'minecraft-stop':
        run = private_json(state / 'minecraft-control.json')['run']
        valid = context.get('homepage_up') is True and status_view(settings, state, 'down', started)
        private_write(path, json.dumps({'run': run, 'commit': revision(), 'at': time.time(), 'valid': valid}))
        return {'W01-11': None}
    saved = private_json(path)
    run = private_json(state / 'confirmation-minecraft-stop.json')['run']
    valid = saved['run'] == run and saved['commit'] == revision() and 0 <= started - saved['at'] < 86400 and saved['valid'] is True
    return {'W01-11': bool(valid and status_view(settings, state, 'up', started))}


######################################################################################################################################################
# restored 関数
# 今回復元した専用PVCを読取り専用で照合し、設定と画像の存在を値を表示せず確認する。
######################################################################################################################################################
def restored(state):
    from confirmation.recovery.confirmation_operations import private_json; from confirmation.recovery.confirmation_operations import restore_record
    from apps import SETTINGS, resource
    from backup import backup_volumes as volumes
    fingerprint = hashlib.sha256(SETTINGS.read_bytes()).hexdigest()
    restore_record(state, fingerprint)
    run = private_json(state / 'restore-verified.json')['run']
    plan = private_json(state / 'operations' / run / 'backup-complete.json')
    items = [row for row in plan['volumes'] if row['namespace'] == 'homepage' and row['name'] == 'homepage-settings']
    if len(items) != 1:
        return {'W01-14': False}
    item = items[0]
    namespace = 'linux-restore-' + run.lower()
    claim = 'check-' + hashlib.sha256(item['key'].encode()).hexdigest()[:16]
    actual = resource('pvc', claim, namespace)
    annotations = actual['metadata'].get('annotations', {})
    if annotations.get('linux-setup-run') != run or annotations.get('linux-source-key') != item['key']:
        return {'W01-14': False}
    if kubectl('-n', namespace, 'get', 'pod', volumes.POD, '--ignore-not-found=true', '-o', 'name').stdout.strip():
        return {'W01-14': None}
    try:
        volumes.pod(namespace, claim, run, writable=False)
        if volumes.content_digest(namespace) != item['content_sha256']:
            return {'W01-14': False}
        present = kubectl('-n', namespace, 'exec', volumes.POD, '--', 'sh', '-ec', 'for name in display.json 1.webp; do if test -s /volume/$name; then printf "present\\n"; else printf "absent\\n"; fi; done').stdout.decode().splitlines()
        if len(present) != 2 or any(value not in ('present', 'absent') for value in present):
            from security.ssh_keys import SetupError
            raise SetupError('保存状態の補足を読み取れません')
        from core.automation_runtime import private_write
        private_write(state / 'confirmation-homepage-restore.json', json.dumps({'run': run, 'settings_present': present[0] == 'present', 'image_present': present[1] == 'present'}))
        return {'W01-14': True}
    finally:
        volumes.release(namespace, run)


######################################################################################################################################################
# direct_denied 関数
# 管理VMから同じ接続先の公開口を肯定確認し、設定口への未認証要求を試す。
######################################################################################################################################################
def direct_denied(settings):
    import urllib.request
    import urllib.error
    from core.automation_runtime import NoRedirect
    from network.homepage_public import hostnames
    service = json.loads(kubectl('-n', 'homepage', 'get', 'service', 'homepage-information', '-o', 'json').stdout)
    host = service['spec']['clusterIP']
    opener = urllib.request.build_opener(NoRedirect())
    lan = settings['network']['service_ips']['homepage']
    try:
        for path in ('/', '/information/weather', '/information/config'):
            with opener.open('http://' + lan + path, timeout=5) as response:
                if response.status != 200:
                    return {'W01-13': None}
    except urllib.error.HTTPError as error:
        error.close()
        return {'W01-13': None}
    except (OSError, urllib.error.URLError):
        return {'W01-13': None}
    # 9000・9001は公開情報専用で設定APIを持たないため、同じ機器から届く時は404になる。
    targets = [('http://' + host + ':' + str(port) + '/api/config', (401, 403) if port == 9002 else (401, 403, 404)) for port in (9000, 9001, 9002)]
    targets += [('http://' + lan + ':' + str(port) + '/api/settings', (401, 403, 404)) for port in (80, 8082)]
    for url, rejected in targets:
        request = urllib.request.Request(url, headers={'Host': hostnames()['homepage_settings']})
        try:
            with opener.open(request, timeout=5):
                return {'W01-13': False}
        except urllib.error.HTTPError as error:
            error.close()
            if error.code not in rejected:
                return {'W01-13': False}
        except (TimeoutError, urllib.error.URLError) as error:
            if isinstance(error, TimeoutError) or isinstance(getattr(error, 'reason', None), TimeoutError):
                continue
            return {'W01-13': None}
    return {'W01-13': True}
