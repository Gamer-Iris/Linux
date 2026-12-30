######################################################################################################################################################
# ファイル   : homepage_settings.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

'''表示設定だけを明示的に組み立て、秘密原本を画面へ丸ごと渡さない。'''
from pathlib import Path
import sys
import json
import re

# 直接実行でもsetupの共通部品を読み込めるよう、基点をそろえる。
sys.path.insert(0, str(next(parent for parent in Path(__file__).resolve().parents if (parent / 'setup.sh').is_file() and (parent / 'site.yml').is_file())))

import yaml
from maintenance.homepage_configuration import background; from maintenance.homepage_configuration import links; from maintenance.homepage_configuration import validate_fields

ROOT = Path(__file__).resolve().parents[3]




APP = ROOT / 'platforms/kubernetes/apps/homepage/site'


######################################################################################################################################################
# verify 関数
# 公開直前にもGitで管理した設定の全項目を照合し、追加した中継widgetや秘密の混入を拒否する。
######################################################################################################################################################
def verify(settings):
    from apps import resource
    from security.ssh_keys import SetupError
    for namespace, name, values in desired(settings):
        if resource('configmap', name, namespace).get('data') != values:
            raise SetupError('Homepageの稼働設定が承認した設定と一致しません')


######################################################################################################################################################
# nginx 関数
# 読取専用の経路を限定し、Cloudflare専用入口以外では転送元ヘッダーを信用しない。
######################################################################################################################################################
def nginx(hostname, service_ip, pod_cidr):
    import ipaddress
    if not re.fullmatch(r'[A-Za-z0-9.-]+', hostname):
        raise ValueError('Homepageの公開名が正しくありません')
    ipaddress.ip_address(service_ip)
    ipaddress.ip_network(pod_cidr)
    servers = []
    paths = ('/', '/api/services', '/api/bookmarks', '/api/widgets', '/api/config/custom.js', '/api/config/custom.css')
    for port, allowed in ((8081, service_ip), (8082, hostname)):
        server = f'listen {port};\nserver_name {allowed};\n'
        if port == 8082:
            server += f'set_real_ip_from {pod_cidr};\nreal_ip_header CF-Connecting-IP;\n'
        server += '''limit_req zone=requests burst=30 nodelay;
limit_req_status 429;
if ($request_method !~ ^(GET|HEAD)$) { return 405; }
proxy_set_header Host $host;
proxy_set_header X-Forwarded-Host $host;
proxy_set_header X-Forwarded-Proto https;
proxy_set_header X-Forwarded-For "";
proxy_set_header X-Real-IP "";
proxy_set_header CF-Connecting-IP "";
proxy_set_header Remote-User "";
proxy_hide_header X-Powered-By;
add_header X-Content-Type-Options nosniff always;
add_header Referrer-Policy no-referrer always;
add_header Cache-Control no-store always;
proxy_connect_timeout 3s;
proxy_read_timeout 10s;
'''
        server += '\n'.join('location = ' + route + ' { proxy_pass http://127.0.0.1:3000; }' for route in paths)
        server += '\nlocation /_next/static/ { proxy_pass http://127.0.0.1:3000; }\n'
        server += 'location = /api/validate { default_type application/json; return 200 "{}"; }\n'
        server += 'location = /api/hash { default_type application/json; return 200 "{}"; }\n'
        for image in ('starlit-lake', 'flame-warrior'):
            server += f'location = /images/{image}.webp {{ proxy_pass http://homepage-information.homepage.svc.cluster.local:9001; }}\n'
        for icon in sorted((APP / 'images/icons').glob('*.svg')):
            if not re.fullmatch('[a-z0-9-]+[.]svg', icon.name):
                raise ValueError('Homepageのロゴ名が正しくありません')
            server += f'location = /images/logo-{icon.name} {{ proxy_pass http://127.0.0.1:3000; }}\n'
        for route in ('weather', 'news', 'holidays'):
            server += f'location = /information/{route} {{ proxy_read_timeout 25s; proxy_pass http://homepage-information.homepage.svc.cluster.local:9000; }}\n'
        for route in ('status', 'config', 'background'):
            server += f'location = /information/{route} {{ proxy_pass http://homepage-information.homepage.svc.cluster.local:9001; }}\n'
        for font in sorted((APP / 'fonts').glob('*.woff2')):
            server += f'location = /fonts/{font.name} {{ proxy_pass http://homepage-information.homepage.svc.cluster.local:9001; }}\n'
        server += 'location = /fonts/fonts.json { proxy_pass http://homepage-information.homepage.svc.cluster.local:9001; }\n'
        server += 'location / { return 404; }\n'
        servers.append(f'server {{ listen {port} default_server; server_name _; return 444; }}\nserver {{\n' + server + '}')
    return '''pid /tmp/nginx.pid;
error_log /dev/null crit;
events { worker_connections 256; }
http {
access_log off;
server_tokens off;
client_max_body_size 1k;
client_body_timeout 5s;
client_header_timeout 5s;
client_body_temp_path /tmp/client;
proxy_temp_path /tmp/proxy;
limit_req_zone $binary_remote_addr zone=requests:1m rate=10r/s;
''' + '\n'.join(servers) + '\n}\n'


######################################################################################################################################################
# desired 関数
# 必要な表示情報をConfigMapに分け、Homepageの認証・状態収集・中継widgetを有効にしない。
######################################################################################################################################################
def desired(settings, root=ROOT):
    validate_fields(settings)
    from network.homepage_public import load
    config = load(root)
    host = config['routes']['homepage']['hostname'] or 'unconfigured.invalid'
    service_ip = config['listener']['address']
    selected = background(config['background'], root / 'platforms/kubernetes/apps/homepage/site/images/backgrounds')
    location = config['location']
    groups = {}
    icons = {
        'proxmox1': 'proxmox', 'proxmox2': 'proxmox', 'proxmox3': 'proxmox', 'argocd': 'argo-cd',
        'router': 'router', 'bluemap1': 'bluemap', 'bluemap2': 'bluemap', 'grafana1': 'grafana', 'grafana2': 'grafana', 'grafana3': 'grafana', 'x': 'twitter', 'chatgpt': 'chatgpt'
    }
    from maintenance.optional_services import services
    active = services(settings, config['routes'])
    rows = links(root)
    for row in rows:
        route = config['links'][row['id']].get('route')
        if route and route not in active:
            row['url'] = ''
        item = {'id': row['id'], 'target': '_blank', 'description': ''}
        icon = icons.get(row['id'], row['id'])
        if (root / 'platforms/kubernetes/apps/homepage/site/images/icons' / (icon + '.svg')).is_file():
            item['icon'] = '/images/logo-' + icon + '.svg'
        if row['url']:
            item['href'] = row['url']
        groups.setdefault(row['group'], []).append({row['name']: item})
    display_links = []
    targets = []
    for row in rows:
        icon = icons.get(row['id'], row['id'])
        display_links.append(dict(row, icon=icon, visible=True))
        configured = config['links'][row['id']]
        if configured.get('route') in active:
            origin = config['routes'][configured['route']]
            targets.append({'id': row['id'], 'link': row['url'], 'url': origin['origin'], 'noTlsVerify': origin['no_tls_verify'], 'requiresConnector': True})
    route_targets = [
        {
            'link': 'https://' + route['hostname'], 'url': route['origin'],
            'noTlsVerify': route['no_tls_verify'], 'requiresConnector': True
        }
        for key, route in config['routes'].items() if key in active
    ]
    runtime = {
        'display': {
            'title': config['title'], 'subtitle': config['subtitle'], 'background': config['background'],
            'font': config['font'], 'positionDesktop': 'right' if config['background'] == 'flame-warrior' else 'center', 'positionMobile': 'center', 'darkness': {'starlit-lake':20, 'flame-warrior':20}[config['background']],
            'timezone': config['timezone'], 'refreshMinutes': config['refresh_minutes'], 'newsFeed': config['news_feed'],
            'location': location, 'links': display_links
        },
        'icons': sorted(path.stem for path in (root / 'platforms/kubernetes/apps/homepage/site/images/icons').glob('*.svg')),
        'groups': list(groups), 'targets': targets, 'routeTargets': route_targets,
        'settingsOrigin': 'https://' + config['routes']['homepage_settings']['hostname'],
        'connector': 'http://cloudflare-status.cloudflare.svc.cluster.local:2000/ready'
    }
    settings_yaml = {
        'title': config.get('title', 'Home'), 'language': 'ja', 'theme': 'dark', 'color': 'slate',
        'hideVersion': True, 'disableUpdateCheck': True, 'showStats': False,
        'disableCollapse': True, 'hideErrors': True,
        'background': {'image': '/images/' + selected['file'], 'blur': '', 'brightness': 100, 'saturate': 100, 'opacity': 100},
        'layout': {name: {'style': 'row', 'columns': 8} for name in groups}
    }
    if not isinstance(settings_yaml['title'], str) or len(settings_yaml['title']) > 100:
        raise ValueError('Homepageの表題を100文字以内にしてください')
    app = root / 'platforms/kubernetes/apps/homepage/site/web'
    css = (app / 'custom.css').read_text(encoding='utf-8') + (app / 'appearance.css').read_text(encoding='utf-8')
    css += '\n#background {background-position:' + selected['desktop'] + '!important}\n'
    css += '@media(max-width:700px){#background{background-position:' + selected['mobile'] + '!important}}\n'
    data = {
        'settings.yaml': yaml.safe_dump(settings_yaml, allow_unicode=True, sort_keys=False),
        'services.yaml': yaml.safe_dump([{group: rows} for group, rows in groups.items()], allow_unicode=True, sort_keys=False),
        'bookmarks.yaml': '[]\n', 'widgets.yaml': '[]\n',
        'docker.yaml': '{}\n', 'kubernetes.yaml': '{}\n',
        'custom.js': 'window.homepageDisplay=' + json.dumps({key: config[key] for key in ('title', 'subtitle', 'timezone', 'refresh_minutes')}, ensure_ascii=True) + ';\n' + (app / 'refresh.js').read_text(encoding='utf-8') + '\n' + (app / 'appearance.js').read_text(encoding='utf-8') + (app / 'custom.js').read_text(encoding='utf-8'), 'custom.css': css,
        'location.json': json.dumps({key: location[key] for key in ('name', 'latitude', 'longitude')}),
        'runtime.json': json.dumps(runtime, ensure_ascii=False),
        'nginx.conf': nginx(host, service_ip, config['listener']['pod_cidr'])
    }
    environment = {
        'HOMEPAGE_AUTH_ENABLED': 'false', 'HOMEPAGE_ALLOWED_HOSTS': host + ',' + service_ip,
        'PORT': '3000', 'HOSTNAME': '0.0.0.0', 'LOG_TARGETS': 'file', 'NODE_ENV': 'production'
    }
    return [('homepage', 'homepage-configuration', data), ('homepage', 'homepage-environment', environment)]


######################################################################################################################################################
# fingerprint 関数
# 背景を含む表示設定を結び付け、再開中の差し替えを検出する。
######################################################################################################################################################
def fingerprint(settings):
    from hashlib import sha256
    return sha256(json.dumps(desired(settings), sort_keys=True).encode()).hexdigest()


######################################################################################################################################################
# main 関数
# Git用のConfigMapを再生成し、PRでの照合に使う。
######################################################################################################################################################
def main():
    from maintenance.homepage_resources import write; from maintenance.homepage_resources import refresh_display_records
    write(ROOT)
    refresh_display_records(ROOT)


if __name__ == '__main__':
    try:
        main()
    except Exception:
        raise SystemExit('Homepageの設定反映を停止しました。設定項目とクラスタの状態を確認してください') from None
