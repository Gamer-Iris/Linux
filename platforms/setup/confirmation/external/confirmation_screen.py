######################################################################################################################################################
# ファイル   : confirmation_screen.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""一時ブラウザーへ認証値を標準入力で渡し、成否だけを持ち帰る。"""
from pathlib import Path
import json
import re

from apps import kubectl
from core.browser_runtime import run_browser
from core.automation_runtime import private_write
from security.ssh_keys import SetupError

ROOT = Path(__file__).resolve().parents[4]


######################################################################################################################################################
# configuration 関数
# 設定済みの窓口と専用認証を組み立てる。
######################################################################################################################################################
def configuration(settings, phase, authentication=False):
    from maintenance.optional_services import enabled
    addresses = settings['network']['service_ips']
    applications = settings['applications']
    targets = {}
    for app, port in [('homepage', 80), ('navidrome', 4533), ('grafana', 80), ('phpmyadmin', 80), ('argocd', 80)]:
        if app == 'navidrome' and not enabled(settings)['smb']:
            continue
        targets[app] = {'url': 'http://' + addresses[app] + ':' + str(port)}
        if app == 'navidrome':
            targets[app].update(user=applications[app]['admin_user'], password=applications[app]['admin_password'])
    targets['grafana'].update(user='admin', password=settings['app_secrets']['monitoring']['grafana_admin_password'])
    targets['argocd'].update(user='admin', password=settings['argocd']['admin_password'])
    database = settings['databases']['database1']
    targets['phpmyadmin'].update(user=database['username'], password=database['password'], database=database['databasename'])
    try:
        data = kubectl('-n', 'monitoring', 'get', 'configmaps', '-l', 'grafana_dashboard=1', '-o', 'json').stdout
        dashboards = [json.loads(v) for cm in json.loads(data)['items'] for k, v in cm.get('data', {}).items() if k.endswith('.json')]
        chart, = [row for row in dashboards if row.get('title') == 'Kubernetes / Compute Resources / Cluster']
        if re.fullmatch('[a-zA-Z0-9_-]+', chart['uid']):
            panels = {str(p['id']): p['title'] for p in chart['panels'] if p.get('targets') and p.get('title')}
            targets['grafana']['dashboard'] = dict(uid=chart['uid'], panels=panels)
    except (SetupError, KeyError, ValueError, TypeError):
        pass
    if authentication:
        return {'targets': targets, 'phase': phase}
    for index in (1, 2):
        deployment = 'minecraft-server' + str(index)
        folder = '/data/plugins/BlueMap/maps/'
        names = kubectl('-n', 'minecraft', 'exec', 'deployment/' + deployment, '--', 'find', folder, '-maxdepth', '1', '-type', 'f', '-name', '*.conf', '-printf', '%f\n').stdout.decode().splitlines()
        dimensions = {}
        for name in names:
            if not re.fullmatch('[A-Za-z0-9_.-]+[.]conf', name):
                raise ValueError('地図の識別子が不正です')
            source = kubectl('-n', 'minecraft', 'exec', 'deployment/' + deployment, '--', 'cat', folder + name).stdout.decode()
            found = re.findall(r'(?m)^dimension\s*:\s*("[^"\r\n]+")\s*$', source)
            if len(found) != 1:
                raise ValueError('地図の対応が不明です')
            dimensions[json.loads(found[0])] = name[:-5]
        order = ('overworld', 'the_nether', 'the_end', 'resource', 'resource_nether', 'resource_the_end')
        targets['map' + str(index)] = {'url': 'http://' + addresses['minecraft_server' + str(index)] + ':8100', 'maps': [dimensions['minecraft:' + name] for name in order]}
    return {'targets': targets, 'phase': phase}


######################################################################################################################################################
# states 関数
# アプリごとの同期状態と版を取り出す。
######################################################################################################################################################
def states(values):
    return {item['metadata']['name']: [item['status']['sync']['status'], item['status']['sync']['revision']] for item in values}


######################################################################################################################################################
# confirm_cli 関数
# 画面と同じ管理者でログインし、同じ一時設定でApplication一覧を取得する。
######################################################################################################################################################
def confirm_cli(settings, checks, applications=None):
    if checks.get('W06-02') is not True:
        return
    import json
    import tempfile
    from core.automation_runtime import command
    from lib.configure_argocd_password import terminal
    checks['W06-02'] = False
    try:
        with tempfile.TemporaryDirectory(prefix='confirmation-argo-') as folder:
            options = ['--port-forward', '--port-forward-namespace', 'argocd', '--grpc-web', '--config', str(Path(folder) / 'config')]
            if not terminal(['argocd', 'login', 'port-forward', '--username', 'admin', *options], [settings['argocd']['admin_password']]):
                return
            data = command(['argocd', 'app', 'list', '-o', 'json', *options], timeout=90).stdout
            rows = json.loads(data)
            live = json.loads(kubectl('-n', 'argocd', 'get', 'applications', '-o', 'json').stdout)['items']
            actual = states(rows)
            from maintenance.optional_services import services
            required = set(services(settings, ('homepage', 'minecraft', 'navidrome', 'monitoring', 'mariadb-phpmyadmin')))
            complete = required <= actual.keys() and len(actual) == len(rows) == len(live)
            checks['W06-02'] = complete and applications == actual == states(live) and all(all(pair) for pair in actual.values())
    except Exception:
        checks['W06-02'] = False


######################################################################################################################################################
# probe 関数
# 固定した実行環境を再利用し、未知の結果や残存を拒否する。
######################################################################################################################################################
def probe(settings, phase):
    payload = configuration(settings, phase)
    answer = run_browser(
        (ROOT / 'platforms/setup/confirmation/external/confirmation_screen_worker.py').read_text(encoding='utf-8'), payload,
        journal=Path.home() / '.local/state/linux-setup/confirmation-resources.json'
    )
    results = answer.get('checks', {})
    if answer.get('cleanup') is not True or not results or any(value is not None and type(value) is not bool for value in results.values()):
        raise ValueError('画面の結果または後片付けが不正です')
    confirm_cli(settings, results, answer.get('applications'))
    return results


######################################################################################################################################################
# maps_only 関数
# 本番の認証・再生を使わず、地図の画面だけを取得する。
######################################################################################################################################################
def maps_only(settings):
    payload = configuration(settings, '画面とゲーム')
    payload['targets'] = {name: target for name, target in payload['targets'].items() if name.startswith('map')}
    result = run_browser((ROOT / 'platforms/setup/confirmation/external/confirmation_screen_worker.py').read_text(encoding='utf-8'), payload, journal=Path.home() / '.local/state/linux-setup/confirmation-resources.json')
    if result.get('cleanup') is not True:
        raise SetupError('地図画面の後片付けを確認できません')
    return {key: value for key, value in result.get('checks', {}).items() if key.startswith('M06-')}


######################################################################################################################################################
# login_only 関数
# 再生を行わず、一時Podの認証と表示だけを照合する。
######################################################################################################################################################
def login_only(settings):
    payload = configuration(settings, '画面とゲーム', authentication=True)
    payload['readonly'] = True
    result = run_browser((ROOT / 'platforms/setup/confirmation/external/confirmation_screen_worker.py').read_text(encoding='utf-8'), payload, journal=Path.home() / '.local/state/linux-setup/confirmation-resources.json')
    if result.get('cleanup') is not True:
        raise SetupError('認証画面の後片付けを確認できません')
    confirm_cli(settings, result.get('checks', {}), result.get('applications'))
    return {key: value for key, value in result.get('checks', {}).items() if key.startswith('W') and key not in ('W03-02',)}
