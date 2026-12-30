#!/usr/bin/env python3
######################################################################################################################################################
# ファイル   : render_environment.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""非secretの環境設定をGitOpsマニフェストへ反映する。"""
from pathlib import Path
import sys
import os
import shutil
import tempfile
import json
import pathlib
import subprocess
import re

# 直接実行でもsetupの共通部品を読み込めるよう、基点をそろえる。
sys.path.insert(0, str(next(parent for parent in Path(__file__).resolve().parents if (parent / 'setup.sh').is_file() and (parent / 'site.yml').is_file())))

import yaml

ROOT = pathlib.Path(__file__).resolve().parents[3]





FILES = [
    "platforms/kubernetes/apps/argo-cd/argo-cd-custom.yml",
    "platforms/kubernetes/argo-cd-apps-deployment1.yml",
    "platforms/kubernetes/argo-cd-apps-deployment2.yml",
    "platforms/kubernetes/argo-cd-apps-deployment3.yml",
    "platforms/kubernetes/apps/metallb/metallb-config.yml",
    "platforms/kubernetes/apps/mariadb-phpmyadmin/mariadb-phpmyadmin-phpmyadmin-deployment.yml",
    "platforms/kubernetes/apps/mariadb-phpmyadmin/mariadb-phpmyadmin-mariadb-deployment.yml",
    "platforms/kubernetes/apps/monitoring/values.yml",
    "platforms/kubernetes/apps/homepage/homepage-deployment.yml",
    "platforms/kubernetes/apps/minecraft/minecraft-proxy.yml",
    "platforms/kubernetes/apps/minecraft/minecraft-deployment.yml",
    "platforms/kubernetes/apps/navidrome/navidrome-deployment.yml",
    "platforms/kubernetes/apps/storages/cephfs-sc.yml",
    "platforms/kubernetes/apps/coredns/coredns-configmap.yml",
]


######################################################################################################################################################
# load_settings 関数
# yqでYAMLをJSONへ変換し、環境値を読み込む。
# @param  path               : 設定ファイルの絶対パス
# @return 値                  : 設定辞書。yq失敗や不正JSONは例外
######################################################################################################################################################
def load_settings(path: pathlib.Path) -> dict:
    raw = subprocess.run(
        ["yq", "eval", "--output-format=json", ".", str(path)],
        check=True, capture_output=True, text=True
    ).stdout
    return json.loads(raw)


######################################################################################################################################################
# desired 関数
# 設定からGit取得元・サービスIP・CephFS・chart版など、反映を許可した非秘密項目だけを選ぶ。
# @param  data               : 設定辞書
# @return 値                  : 置換項目名と文字列値の辞書
######################################################################################################################################################
def desired(data: dict) -> dict[str, str]:
    network = data["network"]
    ips = network["service_ips"]
    storage = data["storage"]
    versions = data["versions"]
    result = {
        "repo": f'{data["github"]["owner"]}/{data["github"]["repo"]}',
        **{
            key: str(ips[key]) for key in (
                "argocd", "alertmanager", "grafana", "prometheus", "phpmyadmin",
                "homepage", "minecraft_proxy", "minecraft_server1",
                "minecraft_server2", "navidrome"
            )
        },
        "mariadb_cluster_ip": str(network["mariadb_cluster_ip"]),
        "metallb_pool": str(network["metallb_pool"]),
        "cephfs_name": str(storage["cephfs_name"]),
        "cephfs_data_pool": str(storage["cephfs_data_pool"]),
        "rook_chart": str(versions["rook_chart"]),
        "sealed_secrets_chart": str(versions["sealed_secrets_chart"]),
        "smb_csi_chart": str(versions["smb_csi_chart"]),
        "monitoring_chart": str(versions["monitoring_chart"]),
        "git_revision": str(versions["git_revision"]),
    }
    return result


# YAMLの位置情報を使って選んだ値だけを変更する。
# コメント、書式、埋込みスクリプト、アプリのイメージと版の指定を保つ。
IP_FIELDS = {
    "argo-cd-custom.yml": ["argocd"],
    "mariadb-phpmyadmin-phpmyadmin-deployment.yml": ["phpmyadmin"],
    "homepage-deployment.yml": ["homepage"],
    "values.yml": ["alertmanager", "grafana", "prometheus"],
    "minecraft-proxy.yml": ["minecraft_proxy"],
    "minecraft-deployment.yml": ["minecraft_server1", "minecraft_server2"],
    "navidrome-deployment.yml": ["navidrome"],
}
CHART_FIELDS = {
    "rook-ceph": "rook_chart", "sealed-secrets": "sealed_secrets_chart",
    "csi-driver-smb": "smb_csi_chart", "kube-prometheus-stack": "monitoring_chart",
}


######################################################################################################################################################
# mappings 関数
# YAMLの辞書と配列を再帰的に辿り、各辞書の項目とノード位置を列挙する。
# @param  node               : 解析済みYAMLノード
# @return 値                  : 項目名から値ノードへの辞書を順にyieldする
######################################################################################################################################################
def mappings(node):
    if isinstance(node, yaml.MappingNode):
        yield {key.value: value for key, value in node.value}
        for _, value in node.value:
            yield from mappings(value)
    elif isinstance(node, yaml.SequenceNode):
        for value in node.value:
            yield from mappings(value)


######################################################################################################################################################
# render 関数
# 指定資材の対応項目だけを置換し、期待するIP・経路・値の個数とYAML構文を確認する。
# @param  text               : 元のYAML
# @param  relative           : 資材の相対パス
# @param  target             : 反映値
# @return 値 : 書式とコメントを保ったYAML。想定外の構造はValueError
######################################################################################################################################################
def render(text: str, relative: str, target: dict) -> str:
    if relative.endswith('coredns-configmap.yml'):
        # アドレスだけを変え、権威ゾーンと拒否する名前を保つ。
        core = yaml.safe_load(text)['data']['Corefile']
        zone = core.split('.:53')[0]
        entries = re.findall(r'(?m)^(\s+)([0-9.]+)(\s+(?:gamer-iris\.server\.com|navidrome\.server\.com|minecraft\.server[12]\.com)\s*)$', zone)
        if len(entries) != 4:
            raise ValueError('Expected four public DNS entries')
        for (_, address, suffix), key in zip(entries, ('homepage', 'navidrome', 'minecraft_server1', 'minecraft_server2')):
            text, count = re.subn(r'(?m)^(\s+)' + re.escape(address) + re.escape(suffix), lambda match: match[1] + target[key] + suffix, text, count=1)
            if count != 1:
                raise ValueError('Missing public DNS entry')
        return text
    edits = []
    ip_keys = iter(IP_FIELDS.get(pathlib.Path(relative).name, []))
    ip_count = 0

    ##################################################################################################################################################
    # replace 関数
    # 値ノードが単一値であることを確認し、後ろから適用する置換候補へ追加する。
    # @param  node               : 置換対象ノード
    # @param  value              : 新しい値
    # @return なし
    ##################################################################################################################################################
    def replace(node, value):
        if not isinstance(node, yaml.ScalarNode):
            raise ValueError(f"Expected scalar in {relative}")
        edits.append((node.start_mark.index, node.end_mark.index, json.dumps(value)))

    for document in yaml.compose_all(text):
        for fields in mappings(document):
            if "loadBalancerIP" in fields:
                key = next(ip_keys, None)
                if key is None:
                    raise ValueError(f"Unexpected loadBalancerIP in {relative}")
                replace(fields["loadBalancerIP"], target[key])
                ip_count += 1
            if "clusterIP" in fields and relative.endswith("mariadb-phpmyadmin-mariadb-deployment.yml"):
                replace(fields["clusterIP"], target["mariadb_cluster_ip"])
            if "addresses" in fields and relative.endswith("metallb-config.yml"):
                addresses = fields["addresses"]
                if not isinstance(addresses, yaml.SequenceNode) or len(addresses.value) != 1:
                    raise ValueError("Expected one MetalLB address range")
                replace(addresses.value[0], target["metallb_pool"])
            if relative.endswith("cephfs-sc.yml"):
                for field, key in (("fsName", "cephfs_name"), ("pool", "cephfs_data_pool")):
                    if field in fields:
                        replace(fields[field], target[key])
            if "repoURL" in fields:
                if "path" in fields or "ref" in fields:
                    replace(fields["repoURL"], f'https://github.com/{target["repo"]}.git')
                    replace(fields["targetRevision"], target["git_revision"])
                elif "chart" in fields and fields["chart"].value in CHART_FIELDS:
                    replace(fields["targetRevision"], target[CHART_FIELDS[fields["chart"].value]])
    if ip_count != len(IP_FIELDS.get(pathlib.Path(relative).name, [])):
        raise ValueError(f"Missing loadBalancerIP in {relative}")
    for start, end, value in sorted(edits, reverse=True):
        text = text[:start] + value + text[end:]
    list(yaml.safe_load_all(text))
    return text


######################################################################################################################################################
# main 関数
# 任意機能の基準を戻し、全環境値の生成を検証して書き出した後に無効機能を除く。
# @return 値                  : 成功は0、引数不正は2。秘密資材の基準コピーは復元しない
######################################################################################################################################################
def main() -> int:
    if len(sys.argv) != 2:
        print("usage: render_environment.py SETTINGS_FILE", file=sys.stderr)
        return 2
    settings = load_settings(pathlib.Path(sys.argv[1]).resolve())
    if os.environ.get('LINUX_SETUP_ORCHESTRATED') == '1':
        from orchestrate import write_generated
        with tempfile.TemporaryDirectory() as temp:
            stage = Path(temp)
            folder = 'platforms/kubernetes'
            source = ROOT / folder
            from maintenance.optional_services import enabled
            ignore = shutil.ignore_patterns('secrets') if all(enabled(settings).values()) else None
            shutil.copytree(source, stage / folder, ignore=ignore, symlinks=True)
            if any(path.is_symlink() for path in (stage / folder).rglob('*')):
                raise ValueError('生成先にリンクがあります')
            render_files(stage, settings)
            write_generated({ROOT / path.relative_to(stage): path.read_bytes() for path in (stage / folder).rglob('*.yml')})
    else:
        render_files(ROOT, settings)
    return 0


######################################################################################################################################################
# render_files 関数
# 指定した作業場所に環境設定を反映する。
######################################################################################################################################################
def render_files(root, settings):
    from maintenance.homepage_settings import desired as homepage_values
    homepage_values(settings, root=root)
    from maintenance.homepage_resources import write as write_homepage
    write_homepage(root)
    target = desired(settings)
    baseline = json.loads((ROOT / "platforms/setup/maintenance/optional-baseline.json").read_text(encoding="utf-8"))
    for relative, text in baseline.items():
        # 構築を再実行しても生成済みの暗号化した認証情報を置き換えない。
        # 任意サービスを再び有効にするときはsetup.sh secretsを再実行する。
        if relative.startswith("platforms/kubernetes/apps/secrets/"):
            continue
        (root / relative).write_text(text, encoding="utf-8", newline="\n")
    # 元ファイルを変更する前に全ての出力を検証する。
    pending = {}
    for relative in FILES:
        path = root / relative
        text = path.read_text(encoding="utf-8")
        updated = render(text, relative, target)
        if updated != text:
            pending[path] = updated
    for path, updated in pending.items():
        path.write_text(updated, encoding="utf-8", newline="\n")
    from network.public_network import write
    write(root, settings)
    from network.homepage_network import write as write_homepage_network
    write_homepage_network(root, settings)
    from maintenance.optional_services import apply
    apply(root, settings)
    print("environment render: " + (", ".join(str(p.relative_to(root)) for p in pending) or "no changes"))


if __name__ == "__main__":
    raise SystemExit(main())
