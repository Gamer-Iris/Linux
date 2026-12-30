#!/usr/bin/env python3
######################################################################################################################################################
# ファイル   : validate_k8s_policy.py
# 引数       : なし
# 復帰値     : 0 （正常終了）
#            : 1 （異常終了）
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Kubernetes manifest lightweight policy gate.

役割:
    kubeconform では拾いにくい運用ポリシーを補助的に検査する。

検査対象:
    platforms/kubernetes/apps 配下の YAML manifest。
    Helm values.yaml は Kubernetes manifest ではないため除外する。

戻り値:
    0: duplicate resource なし
    1: duplicate resource あり

注意:
    本番の直接指定imageはdigest固定を必須にする。
    resources は requests 中心で確認し、limits は一律必須にしない。
"""

import sys
import fnmatch
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import yaml
from core.manifest_paths import is_manifest_path
from network.public_security import workload_errors
from network.calico_pools import APPS, manifest_valid


SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parents[2]
ROOT = REPO_ROOT / "platforms/kubernetes/apps"
BOOTSTRAP = REPO_ROOT / "platforms/setup/bootstrap/bootstrap.sh"
SETUP = REPO_ROOT / "platforms/setup/setup.sh"
IMAGE_CAPTURE = REPO_ROOT / "platforms/setup/tools/capture-runtime-images.sh"
DATABASE_MANIFEST = ROOT / "mariadb-phpmyadmin/mariadb-phpmyadmin-mariadb-deployment.yml"
WARNING_KINDS = {"Deployment", "StatefulSet", "DaemonSet", "CronJob", "Job"}
LATEST_ALLOWED_IMAGES = {
    "alpine",
    "bitnami/kubectl",
    "cloudflare/cloudflared",
    "deluan/navidrome",
    "itzg/bungeecord",
    "itzg/mc-backup",
    "mariadb",
    "phpmyadmin/phpmyadmin",
}


######################################################################################################################################################
# iter_yaml_documents 関数
# YAML文書を順に返し、構文エラーはCIで検出できるように再送出する。
######################################################################################################################################################
def iter_yaml_documents(path: Path):
    try:
        with path.open(encoding="utf-8") as handle:
            yield from yaml.safe_load_all(handle)
    except yaml.YAMLError as exc:
        print(f"ERROR: YAML parse failed: {path}: {exc}", file=sys.stderr)
        raise


######################################################################################################################################################
# containers_from 関数
# 種類別にPodテンプレートの位置を判断し、ワークロード定義からcontainers配列を取得する。
######################################################################################################################################################
def containers_from(doc):
    kind = doc.get("kind")
    if kind in {"Deployment", "StatefulSet", "DaemonSet"}:
        return doc.get("spec", {}).get("template", {}).get("spec", {}).get("containers", [])
    if kind == "Job":
        return doc.get("spec", {}).get("template", {}).get("spec", {}).get("containers", [])
    if kind == "CronJob":
        return (
            doc.get("spec", {})
            .get("jobTemplate", {})
            .get("spec", {})
            .get("template", {})
            .get("spec", {})
            .get("containers", [])
        )
    return []


######################################################################################################################################################
# homepage_directory_valid 関数
# Homepageの配備対象を直下だけに保ち、画面の原本の再帰読込みを拒否する。
######################################################################################################################################################
def homepage_directory_valid(documents):
    applications = [doc for doc in documents if isinstance(doc, dict) and doc.get('kind') == 'Application' and doc.get('metadata', {}).get('name') == 'homepage']
    if len(applications) != 1:
        return False
    spec = applications[0].get('spec', {})
    source = spec.get('source', {})
    directory = source.get('directory', {})
    return (
        not spec.get('sources') and source.get('path') == './platforms/kubernetes/apps/homepage'
        and isinstance(directory, dict) and directory.get('recurse', False) is False
    )


######################################################################################################################################################
# loadbalancer_errors 関数
# 全ServiceとchartのService設定で、送信元を保持するLocalを必須にする。
######################################################################################################################################################
def loadbalancer_errors(value):
    if isinstance(value, list):
        return sum(loadbalancer_errors(item) for item in value)
    if not isinstance(value, dict):
        return 0
    own = int(value.get('type') == 'LoadBalancer' and value.get('externalTrafficPolicy') != 'Local')
    return own + sum(loadbalancer_errors(item) for item in value.values())


######################################################################################################################################################
# main 関数
# Kubernetes manifest の重複と軽量ポリシーを検査する。
######################################################################################################################################################
def main() -> int:
    warnings = 0
    errors = 0
    seen = {}

    for path in ROOT.rglob('*.yml'):
        if not any(part in path.relative_to(ROOT).parts for part in ('site', 'settings', 'monitor', 'secrets')):
            count = loadbalancer_errors(list(iter_yaml_documents(path)))
            if count:
                print('ERROR: LoadBalancer requires externalTrafficPolicy Local: ' + path.name, file=sys.stderr)
                errors += count

    applications = [doc for path in sorted(ROOT.parent.glob('argo-cd-apps-deployment*.yml')) for doc in iter_yaml_documents(path)]
    errors += len(directory_errors(ROOT.parent, applications))
    if not homepage_directory_valid(applications):
        print('ERROR: Homepage must read only its manifest directory without recursion', file=sys.stderr)
        errors += 1

    bootstrap = BOOTSTRAP.read_text(encoding="utf-8")
    if 'apply_reviewed_versions' not in bootstrap or '/releases/latest' in bootstrap or 'stable.txt' in bootstrap:
        print("ERROR: bootstrap must use only the reviewed version lock", file=sys.stderr)
        errors += 1

    setup = SETUP.read_text(encoding="utf-8")
    if not IMAGE_CAPTURE.is_file() or "capture_runtime_images" not in setup:
        print("ERROR: setup must capture runtime image digests", file=sys.stderr)
        errors += 1

    database = list(iter_yaml_documents(DATABASE_MANIFEST))
    services = [row for row in database if row.get('kind') == 'Service' and row['metadata']['name'] == 'mariadb-phpmyadmin-mariadb-service']
    if len(services) != 1 or services[0]['spec'].get('type', 'ClusterIP') != 'ClusterIP':
        print('ERROR: MariaDB must remain a single internal Service', file=sys.stderr)
        errors += 1

    for abs_path in sorted(ROOT.rglob("*.y*ml")):
        if not is_manifest_path(abs_path, ROOT):
            continue
        if abs_path.name == "values.yaml":
            continue
        path = abs_path.relative_to(REPO_ROOT).as_posix()
        for index, doc in enumerate(iter_yaml_documents(abs_path), start=1):
            if not isinstance(doc, dict):
                continue
            if not manifest_valid(doc):
                print(f'ERROR: {path}#{index}: Calico pool assignment', file=sys.stderr)
                errors += 1
            kind = doc.get("kind")
            meta = doc.get("metadata") or {}
            name = meta.get("name")
            if name in ('image-refresh', 'minecraft-image-refresh', 'allow-image-refresh'):
                print('ERROR: update work must use the approved upgrade entry', file=sys.stderr)
                errors += 1
            namespace = meta.get("namespace", "default")

            if kind and name:
                key = (kind, namespace, name)
                if key in seen:
                    print(f"ERROR: duplicate resource {key}: {seen[key]} and {path}", file=sys.stderr)
                    errors += 1
                seen[key] = path

            if kind in ('Deployment', 'CronJob'):
                for reason in workload_errors(doc):
                    print(f'ERROR: {path}#{index}: {kind}/{name} {reason}', file=sys.stderr)
                    errors += 1
            if kind in WARNING_KINDS and not meta.get("namespace"):
                print(f"WARNING: {path}#{index}: {kind}/{name} has no metadata.namespace")
                warnings += 1

            for container in containers_from(doc):
                image = str(container.get("image", ""))
                cname = container.get("name", "<unnamed>")
                if '@sha256:' not in image:
                    print(f"ERROR: {path}#{index}: container {cname} is not digest-pinned")
                    errors += 1
                resources = container.get("resources")
                if not resources:
                    print(f"INFO: {path}#{index}: container {cname} has no resources")
                elif "requests" not in resources:
                    print(f"INFO: {path}#{index}: container {cname} has resources but no requests")

    for namespace, name in APPS:
        if ('Deployment', namespace, name) not in seen:
            print('ERROR: missing management deployment: ' + name, file=sys.stderr)
            errors += 1
    print(f"K8s policy: {errors} errors, {warnings} warnings")
    return 1 if errors else 0


######################################################################################################################################################
# directory_errors 関数
# 配備の段階と全Applicationの直下を確認し、値の誤配備を拒否する。
######################################################################################################################################################
def directory_errors(kubernetes, applications):
    errors = []
    if {p.name for p in kubernetes.iterdir() if p.is_file()} != {f'argo-cd-apps-deployment{i}.yml' for i in (1, 2, 3)}:
        errors.append('Kubernetes直下のファイルが配備の3段階と一致しません')
    for app in applications:
        if not isinstance(app, dict) or app.get('kind') != 'Application':
            continue
        spec = app.get('spec', {})
        for source in spec.get('sources', [spec.get('source', {})]):
            directory = source.get('directory', {})
            if not isinstance(directory, dict) or directory.get('recurse', False) is not False:
                errors.append('Applicationの再帰読込みは許可しません')
                continue
            if 'path' not in source:
                continue
            relative = Path(source['path'])
            folder = kubernetes.parents[1] / relative
            if relative.is_absolute() or '..' in relative.parts or not folder.is_dir():
                errors.append('Applicationの配備先がありません')
                continue
            if folder.name in ('argo-cd', 'calico', 'kube-proxy', 'rook-ceph'):
                errors.append('setup専用のフォルダはApplicationで配備しません')
            for path in folder.iterdir():
                if not path.is_file() or path.suffix not in ('.yml', '.yaml', '.json'):
                    continue
                try:
                    documents = list(iter_yaml_documents(path))
                    pattern = directory.get('exclude', '')
                    patterns = pattern[1:-1].split(',') if pattern.startswith('{') and pattern.endswith('}') else [pattern]
                    excluded = any(fnmatch.fnmatchcase(path.name, value) for value in patterns)
                    include = directory.get('include', '')
                    include_patterns = include[1:-1].split(',') if include.startswith('{') and include.endswith('}') else [include]
                    excluded = excluded or bool(include and not any(fnmatch.fnmatchcase(path.name, value) for value in include_patterns))
                    manifest = any(isinstance(doc, dict) and all(doc.get(key) for key in ('apiVersion', 'kind', 'metadata')) for doc in documents)
                    if excluded and manifest and (folder.name, path.name) != ('storages', 'smb-pvc-navidrome-music.yml'):
                        errors.append('配備用manifestがexcludeで外されています: ' + path.name)
                    if not excluded and any(doc is not None and (not isinstance(doc, dict) or not all(doc.get(key) for key in ('apiVersion', 'kind', 'metadata'))) for doc in documents):
                        errors.append('Application直下にmanifest以外があります: ' + path.name)
                except yaml.YAMLError:
                    errors.append('Application直下の形式が不正です: ' + path.name)
    for error in errors:
        print('ERROR: ' + error, file=sys.stderr)
    return errors


if __name__ == "__main__":
    sys.exit(main())
