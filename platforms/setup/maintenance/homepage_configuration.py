######################################################################################################################################################
# ファイル   : homepage_configuration.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""1つの画面用に29件を生成し、配備前に背景とリンクを検査する。"""
import hashlib
import json
from pathlib import Path
import re
from urllib.parse import urlsplit
import yaml




ASSETS = Path(__file__).resolve().parents[2] / 'kubernetes/apps/homepage/site/images/backgrounds'


######################################################################################################################################################
# background 関数
# 承認済みの名前、WebPの長さ、配布物の照合値を確認して位置指定を返す。
######################################################################################################################################################
def background(name, assets=ASSETS):
    if name not in ('starlit-lake', 'flame-warrior'):
        raise ValueError('homepage.backgroundを承認済みの背景名にしてください')
    metadata = json.loads((assets / 'backgrounds.json').read_text(encoding='utf-8'))[name]
    path = assets / (name + '.webp')
    if path.is_symlink() or metadata['file'] != path.name:
        raise ValueError('背景画像の参照先が正しくありません')
    raw = path.read_bytes()
    if (
        len(raw) > 500000 or len(raw) < 20 or raw[:4] != b'RIFF' or raw[8:12] != b'WEBP'
        or int.from_bytes(raw[4:8], 'little') + 8 != len(raw)
        or hashlib.sha256(raw).hexdigest() != metadata['sha256']
    ):
        raise ValueError('背景画像が壊れているか、承認した画像と違います')
    return dict(metadata)


GROUPS = (
    ('Infrastructure', ('proxmox1', 'proxmox2', 'proxmox3', 'router', 'truenas', 'argocd', 'cloudflare', 'tailscale')),
    ('Monitoring', ('grafana1', 'grafana2', 'grafana3', 'prometheus')),
    ('Minecraft', ('minecraft', 'papermc', 'bluemap1', 'bluemap2')),
    ('Media / Entertainment', ('navidrome', 'youtube', 'niconico', 'x')),
    ('Tools / Dev', ('phpmyadmin', 'github')),
    ('Web / Info', ('google', 'yahoo', 'amazon', 'wikipedia', 'distrowatch', 'chatgpt', 'claude')),
)
NAMES = dict(
    zip(
        (identity for _, identities in GROUPS for identity in identities),
        (
            'Proxmox 1', 'Proxmox 2', 'Proxmox 3', 'Buffalo Router', 'TrueNAS', 'ArgoCD', 'Cloudflare', 'Tailscale',
            'Grafana 1', 'Grafana 2', 'Grafana 3', 'Prometheus', 'Minecraft', 'PaperMC', 'BlueMap 1', 'BlueMap 2',
            'Navidrome', 'YouTube', 'ニコニコ動画', 'X (Twitter)', 'phpMyAdmin', 'GitHub', 'Google', 'Yahoo!', 'Amazon', 'Wikipedia',
            'DistroWatch', 'ChatGPT', 'Claude'
        )
    )
)
OFFICIAL = dict(
    zip(
        (
            'cloudflare', 'tailscale', 'minecraft', 'papermc', 'youtube', 'niconico', 'x', 'github', 'google', 'yahoo',
            'amazon', 'wikipedia', 'distrowatch', 'chatgpt', 'claude'
        ),
        (
            'https://www.cloudflare.com/', 'https://tailscale.com/', 'https://www.minecraft.net/', 'https://papermc.io/',
            'https://www.youtube.com/', 'https://www.nicovideo.jp/', 'https://x.com/', 'https://github.com/',
            'https://www.google.com/', 'https://www.yahoo.co.jp/', 'https://www.amazon.co.jp/', 'https://www.wikipedia.org/',
            'https://distrowatch.com/', 'https://chatgpt.com/', 'https://claude.ai/'
        )
    )
)


######################################################################################################################################################
# links 関数
# 29件を1つの一覧にし、空のURLは押せないカードとして残す。
######################################################################################################################################################
def links(settings):
    from network.homepage_public import load; from network.homepage_public import safe_url
    public = load(settings) if isinstance(settings, (str, Path)) else load()
    result = []
    for group, identities in GROUPS:
        for identity in identities:
            item = public['links'][identity]
            url = item.get('url', '')
            if 'route' in item:
                host = public['routes'][item['route']]['hostname']
                url = 'https://' + host + item['path'] if host and item['path'] else ''
            result.append({'id': identity, 'name': NAMES[identity], 'group': group, 'url': safe_url(url)})
    return result


######################################################################################################################################################
# validate_fields 関数
# ひな型と公開経路にない項目を拒否し、設定値を表示しない。
######################################################################################################################################################
def validate_fields(settings):
    from network.homepage_public import load
    template = yaml.safe_load((ASSETS.parents[5] / 'settings/settings_secret_template.yml').read_text(encoding='utf-8'))
    groups = {
        ('applications',): template['applications'],
        ('applications', 'homepage'): template['applications']['homepage'],
        ('databases',): template['databases'],
        ('network', 'service_ips'): template['network']['service_ips'],
        ('cloudflare', 'hostnames'): load(ready=False)['routes'],
    }
    invalid = []
    for path, allowed in groups.items():
        value = settings
        for key in path:
            value = value.get(key, {}) if isinstance(value, dict) else None
        if not isinstance(value, dict) or set(value) - set(allowed):
            invalid.append('.'.join(path))
    if invalid:
        raise ValueError('設定の項目名を確認してください: ' + ', '.join(invalid))
