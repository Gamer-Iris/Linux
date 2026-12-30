#!/usr/bin/env python3
######################################################################################################################################################
# ファイル   : validate_settings.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""settings_secret.yml の意味検証。標準入力には yq -o=json の出力を渡す。"""
from pathlib import Path
import sys

# 直接実行でもsetupの共通部品を読み込めるよう、基点をそろえる。
sys.path.insert(0, str(next(parent for parent in Path(__file__).resolve().parents if (parent / 'setup.sh').is_file() and (parent / 'site.yml').is_file())))


import ipaddress
import json
import os
import re

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from bootstrap.inventory_names import host_alias
from core.version_lock import compatible
from network.calico_pools import pools
from apps import validate_app_settings
from security.password_policy import SERVICE_NAMES, node_label, policy_errors
from security.security_settings import errors as security_errors


######################################################################################################################################################
# fail 関数
# 設定検査のエラーを標準エラーへ表示する。
# @param  message            : 検査で作成した説明
# @return なし
######################################################################################################################################################
def fail(message: str) -> None:
    print(f"ERROR: {message}", file=sys.stderr)


######################################################################################################################################################
# main 関数
# 標準入力の設定を検査し、構築前に見つかる不整合をまとめて報告する。
# @param  -
# @return 値                  : 0: 合格、1: 設定不正、2: 未対応引数
######################################################################################################################################################
def main() -> int:
    unknown_args = [arg for arg in sys.argv[1:] if arg != "--allow-unreviewed"]
    if unknown_args:
        fail("不明な引数です")
        return 2
    allow_unreviewed = "--allow-unreviewed" in sys.argv[1:]

    try:
        data = json.load(sys.stdin)
    except (json.JSONDecodeError, TypeError):
        fail("settings YAML を JSON として読み込めません")
        return 1

    from security.security_settings import removed_item
    message = removed_item(data)
    if message:
        fail(message)
        return 1
    errors: list[str] = policy_errors(data) + security_errors(data)
    from maintenance.homepage_configuration import validate_fields
    try:
        validate_fields(data)
    except ValueError:
        errors.append("未知の項目または形式の不一致があります。設定の項目名を確認してください")
    nodes = data.get("nodes", {})
    control_planes = nodes.get("control_plane") or []
    if len(control_planes) != 1:
        errors.append("nodes.control_plane はサポート対象どおり正確に1台にしてください")

    aliases: dict[str, str] = {}
    node_ips: list[ipaddress._BaseAddress] = []
    seen_node_ips: dict[str, str] = {}
    for group in ("control_plane", "workers", "proxmox"):
        entries = nodes.get(group) or []
        if not isinstance(entries, list):
            errors.append(f"nodes.{group} は配列で指定してください")
            continue
        for index, node in enumerate(entries):
            label = node_label(group, index, node)
            try:
                node_ip = ipaddress.ip_address(str(node.get("ip", "")))
                node_ips.append(node_ip)
                if str(node_ip) in seen_node_ips:
                    errors.append(f"{label}.ip と {seen_node_ips[str(node_ip)]}.ip のnode IP が重複しています")
                seen_node_ips[str(node_ip)] = label
            except ValueError:
                errors.append(f"{label}.ip が有効なIPアドレスではありません")
            alias = host_alias(group, index, node)
            if alias in aliases:
                errors.append(f"{label}.name と {aliases[alias]}.name のinventory alias が重複しています")
            aliases[alias] = label
            user = node.get("username") or data.get("username", "")
            if not re.fullmatch(r"[A-Za-z0-9_.-]+", str(user)):
                errors.append(f"{label}.username が不正です")
            if node.get("name") and user != node["name"]:
                errors.append(f"{label}.username はサーバー名と同じにしてください")
            key = os.path.expanduser(str(node.get("key") or data.get("key", "")))
            if not key:
                errors.append(f"{label}.key のSSH秘密鍵が未設定です")

    protected = (data.get("safety") or {}).get("protected_hosts")
    if not isinstance(protected, list) or not all(isinstance(host, dict) for host in protected):
        errors.append("safety.protected_hosts は配列で指定してください（対象がなければ []）")
    else:
        for index, host in enumerate(protected):
            try:
                protected_ip = ipaddress.ip_address(str(host.get("ip", "")))
            except ValueError:
                errors.append(f"safety.protected_hosts[{index}].ip が有効なIPアドレスではありません")
                continue
            if protected_ip in node_ips:
                errors.append(f"safety.protected_hosts[{index}] は操作対象の node と重複しています")

    network = data.get("network", {})
    kubernetes = data.get("kubernetes", {})
    field = "network.lan_cidr"
    try:
        lan = ipaddress.ip_network(str(network.get("lan_cidr", "")), strict=False)
        field = "kubernetes.pod_network_cidr"
        pod = ipaddress.ip_network(str(kubernetes.get("pod_network_cidr", "")), strict=False)
        try:
            pools(str(kubernetes.get("pod_network_cidr", "")))
        except ValueError:
            errors.append("kubernetes.pod_network_cidr は /22 以上の広さのIPv4ネットワークにしてください")
        field = "kubernetes.service_network_cidr"
        service = ipaddress.ip_network(str(kubernetes.get("service_network_cidr", "")), strict=False)
        if lan.overlaps(pod) or lan.overlaps(service) or pod.overlaps(service):
            errors.append("network.lan_cidr、kubernetes.pod_network_cidr、kubernetes.service_network_cidr は相互に重複させないでください")
        for address in node_ips:
            if address not in lan:
                errors.append(f"{seen_node_ips[str(address)]}.ip が network.lan_cidr の範囲外です")
        service_ips = network.get("service_ips", {})
        if not isinstance(service_ips, dict):
            errors.append("network.service_ips は辞書にしてください")
            service_ips = {}
        seen: dict[str, str] = {}
        service_addresses = []
        service_fields = {key: "network.service_ips." + key for key in SERVICE_NAMES}
        for name, raw in service_ips.items():
            field = service_fields.get(name, "network.service_ips（未知の項目）")
            address = ipaddress.ip_address(str(raw))
            if address not in lan:
                errors.append(f"{field} がLAN範囲外です")
            if str(address) in seen:
                errors.append(f"{field} と {seen[str(address)]} のService IP が重複しています")
            seen[str(address)] = field
            service_addresses.append((address, field))
        field = "network.metallb_pool"
        pool_text = str(network.get("metallb_pool", ""))
        pool_start_text, pool_end_text = pool_text.split("-", 1)
        pool_start = ipaddress.ip_address(pool_start_text)
        pool_end = ipaddress.ip_address(pool_end_text)
        if pool_start not in lan or pool_end not in lan or int(pool_start) > int(pool_end):
            errors.append("network.metallb_pool がLAN内の有効な開始-終了範囲ではありません")
        for address, field in service_addresses:
            if not (int(pool_start) <= int(address) <= int(pool_end)):
                errors.append(f"{field} がMetalLB pool範囲外です")
        for address in node_ips:
            if int(pool_start) <= int(address) <= int(pool_end):
                errors.append(f"{seen_node_ips[str(address)]}.ip がMetalLB poolと重複しています")
            if str(address) in seen:
                errors.append(f"{seen_node_ips[str(address)]}.ip が {seen[str(address)]} と重複しています")
        field = "network.gateway"
        gateway = ipaddress.ip_address(str(network.get("gateway", "")))
        if gateway not in lan:
            errors.append("network.gateway がLAN範囲外です")
        if gateway in node_ips or str(gateway) in seen:
            errors.append("network.gateway がnode IPまたはService IPと重複しています")
        dns_servers = network.get("dns_servers") or []
        if not isinstance(dns_servers, list):
            errors.append("network.dns_servers は配列で指定してください")
            dns_servers = []
        for index, raw in enumerate(dns_servers):
            field = f"network.dns_servers[{index}]"
            dns = ipaddress.ip_address(str(raw))
            if dns.version != lan.version:
                errors.append(f"{field} のIPバージョンがLANと一致しません")
            elif dns not in lan:
                errors.append(f"{field} がnetwork.lan_cidrの範囲外です")
            if dns in node_ips or str(dns) in seen:
                errors.append(f"{field} がnode IPまたはService IPと重複しています")
        field = "network.mariadb_cluster_ip"
        db_ip = ipaddress.ip_address(str(network.get("mariadb_cluster_ip", "")))
        if db_ip not in service:
            errors.append("network.mariadb_cluster_ip がService CIDR範囲外です")
    except ValueError:
        errors.append(f"{field} のIPまたはCIDRが不正です")

    versions = data.get("versions", {})
    if not re.fullmatch(r"v\d+\.\d+\.\d+", str(versions.get("yq", ""))):
        errors.append("versions.yq は bootstrap.sh で解決された X.Y.Z または vX.Y.Z にしてください")
    if not re.fullmatch(r"v\d+\.\d+\.\d+", str(versions.get("kubeseal", ""))):
        errors.append("versions.kubeseal は bootstrap.sh で解決された X.Y.Z または vX.Y.Z にしてください")
    if not re.fullmatch(r"v\d+\.\d+\.\d+", str(versions.get("helm", ""))):
        errors.append("versions.helm は bootstrap.sh で解決された X.Y.Z または vX.Y.Z にしてください")
    if not re.fullmatch(r"v\d+\.\d+\.\d+", str(versions.get("calico", ""))):
        errors.append("versions.calico は bootstrap.sh で解決された X.Y.Z または vX.Y.Z にしてください")
    if not re.fullmatch(r"v?\d+\.\d+\.\d+", str(versions.get("rook_chart", ""))):
        errors.append("versions.rook_chart は bootstrap.sh で解決された X.Y.Z または vX.Y.Z にしてください")
    for key in ("sealed_secrets_chart", "smb_csi_chart", "monitoring_chart", "metallb_chart", "argocd_chart"):
        if not re.fullmatch(r"\d+\.\d+\.\d+", str(versions.get(key, ""))):
            errors.append(f"versions.{key} は bootstrap.sh で解決された X.Y.Z にしてください")
    if not re.fullmatch(r"\d+\.\d+", str(kubernetes.get("version_minor", ""))):
        errors.append("kubernetes.version_minor は bootstrap.sh で解決された X.Y にしてください")
    if not re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", str(versions.get("resolved_at", ""))):
        errors.append("versions.resolved_at は bootstrap.sh が記録した UTC 日時にしてください")
    if not allow_unreviewed and not compatible(data):
        errors.append("versions / kubernetes が資材で互換性確認した組み合わせと一致しません。versions.lock.jsonをレビューしてください")

    errors.extend('設定を記入してください: ' + item for item in validate_app_settings(data))
    from network.cloudflare_initial import validate as validate_cloudflare
    errors.extend('設定を記入してください: ' + item for item in validate_cloudflare(data))
    from backup.backup_store import validate as validate_backup
    errors.extend('設定を記入してください: ' + item for item in validate_backup(data))
    for key in ("cephfs_name", "cephfs_data_pool", "rbd_pool"):
        if not str((data.get("storage") or {}).get(key, "")).strip():
            errors.append(f"storage.{key} は必須です")

    appnotice = data.get("appnotice") or {}
    if appnotice.get("enabled") not in (True, False):
        errors.append("appnotice.enabled は true または false にしてください")
    if appnotice.get("enabled"):
        for key in ("ip", "username"):
            value = str(appnotice.get(key, "")).strip()
            if not value or "環境に合わせてください" in value:
                errors.append(f"appnotice.enabled=true の場合は appnotice.{key} が必須です")

    smb = data.get("smb") or {}
    smb_share = str(smb.get("share", "")).strip()
    if (data.get("features", {}).get("smb", True) and (not re.fullmatch(r"[A-Za-z0-9_. -]+", smb_share) or smb_share in {".", ".."})):
        errors.append("smb.share はTrueNASの有効なSMB共有名にしてください")

    databases = data.get("databases") or {}
    database_address = str(databases.get("address", "")).strip()
    internal_database_dns = "mariadb-phpmyadmin-mariadb-service.mariadb-phpmyadmin.svc.cluster.local"
    if database_address not in {internal_database_dns, str(network.get("mariadb_cluster_ip", ""))} or not database_address:
        errors.append("databases.address は内部MariaDB ServiceのDNS名またはnetwork.mariadb_cluster_ipと同じIPにしてください（portは付けない）")
    database_users: dict[str, str] = {}
    for key in ("database1", "database2", "database3"):
        database = databases.get(key) or {}
        for field in ("databasename", "username"):
            value = str(database.get(field, "")).strip()
            if not re.fullmatch(r"[A-Za-z0-9_]+", value):
                errors.append(f"databases.{key}.{field} は英数字とunderscoreだけで指定してください")
        username = str(database.get("username", "")).strip()
        password = str(database.get("password", ""))
        if username in database_users:
            previous_key = database_users[username]
            previous_password = str(databases[previous_key].get("password", ""))
            if password != previous_password:
                errors.append(
                    f"databases.{previous_key} と databases.{key} は同じusernameですがpasswordが異なります"
                )
        elif username:
            database_users[username] = key

    # github.enabledによらずgithub.ownerとgithub.repoは必須で、仮値は参照先が存在しない。
    # render_environment.pyが監視用$valuesを含むArgo CDアプリのrepoURLを上書きする。
    github = data.get("github") or {}
    placeholder_repo_values = {"", "YOUR_GITHUB_OWNER", "YOUR_REPOSITORY"}
    for key in ("owner", "repo"):
        value = str(github.get(key, "")).strip()
        if value in placeholder_repo_values or "環境に合わせてください" in value:
            errors.append(f"github.{key} が未設定またはプレースホルダのままです。GitHub 初期登録で push した実際の repository owner/name を設定してください")

    for message in errors:
        fail(message)
    if errors:
        return 1
    print("settings semantic validation: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
