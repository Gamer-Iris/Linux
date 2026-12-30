######################################################################################################################################################
# ファイル   : upgrade_runtime.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""承認済み配布物を1台・1アプリずつ反映する更新用の実行処理。"""
import hashlib
import base64
import io
import json
import os
from pathlib import Path
import re
import tarfile

import yaml
import apps
from bootstrap import argocd_apply
from core.automation_runtime import command; from core.automation_runtime import private_write
from core.operations_runtime import Remote
from security.ssh_keys import SetupError; from security.ssh_keys import with_values
from maintenance.update_operations import ceph; from maintenance.update_operations import drain_node
from versions.version_sources import fetch

ROOT = Path(__file__).resolve().parents[3]




NODES = ('ubuntu-101', 'ubuntu-201', 'ubuntu-301')


######################################################################################################################################################
# verified_artifact 関数
# 退避済み配布物も再downloadした物も、承認済みのSHA256で毎回照合する。
######################################################################################################################################################
def verified_artifact(item, folder, name):
    if not re.fullmatch('[A-Za-z0-9_.-]+', name) or not re.fullmatch('[a-f0-9]{64}', item['sha256']):
        raise SetupError('配布物の識別子が不正です')
    path = folder / name
    if path.is_symlink():
        raise SetupError('配布物の保存先がリンクです')
    raw = path.read_bytes() if path.exists() else fetch(item['url'])
    if hashlib.sha256(raw).hexdigest() != item['sha256']:
        raise SetupError('更新配布物のchecksumが一致しません')
    if not path.exists():
        private_write(path, raw)
    return raw


######################################################################################################################################################
# kubernetes_script 関数
# kubeadmを先に更新し、node退避後にkubeletとkubectlを更新してholdを戻す。
######################################################################################################################################################
def kubernetes_script(node, target, phase):
    if node not in NODES or phase not in ('kubeadm', 'kubelet') or not re.fullmatch(r'1\.\d+\.\d+', target):
        raise SetupError('Kubernetes更新の対象または版が不正です')
    minor = '.'.join(target.split('.')[:2])
    script = '''set -euo pipefail
[ "$(hostname -s)" = "$NODE" ]
trap 'apt-mark hold kubeadm kubelet kubectl >/dev/null' EXIT
'''
    if phase == 'kubeadm':
        script += '''work=$(mktemp -d)
trap 'apt-mark hold kubeadm kubelet kubectl >/dev/null; rm -rf -- "$work"' EXIT
curl --fail --silent --show-error --location --proto '=https' --proto-redir '=https' "https://pkgs.k8s.io/core:/stable:/v${MINOR}/deb/Release.key" > "$work/key"
gpg --batch --dearmor --output "$work/key.gpg" "$work/key"
install -m 0644 "$work/key.gpg" /etc/apt/keyrings/linux-upgrade-kubernetes.gpg
test ! -L /etc/apt/sources.list.d/kubernetes.list
printf 'deb [signed-by=/etc/apt/keyrings/linux-upgrade-kubernetes.gpg] https://pkgs.k8s.io/core:/stable:/v%s/deb/ /\\n' "$MINOR" > /etc/apt/sources.list.d/kubernetes.list
apt-get update -qq
apt-mark unhold kubeadm
DEBIAN_FRONTEND=noninteractive apt-get install -y --allow-change-held-packages "kubeadm=${TARGET}-1.1"
[ "$(kubeadm version -o short)" = "v${TARGET}" ]
'''
        if node == 'ubuntu-101':
            # 更新前の管理元と同じ写しだけを管理ユーザーの権限で置き換える。
            script += '''kubeadm upgrade plan "v${TARGET}"
before=$(sha256sum < /etc/kubernetes/admin.conf)
kubeadm upgrade apply -y "v${TARGET}"
ADMIN_BEFORE="$before" runuser -u "$SUDO_USER" -- bash -ec '
umask 077
cd "$HOME/.kube"
test ! -L config
new=$(mktemp .config.XXXXXXXX)
trap "rm -f -- $new" EXIT
cat > "$new"
test -s "$new"
chmod 600 "$new"
if ! test -f config || test "$(sha256sum < config)" != "$ADMIN_BEFORE"; then
    echo kubeconfig-drift
    exit 0
fi
mv -fT "$new" config
test "$(stat -c %u:%a config)" = "$(id -u):600"
' < /etc/kubernetes/admin.conf
'''
        else:
            script += 'kubeadm upgrade node\n'
    else:
        script += '''apt-mark unhold kubelet kubectl
DEBIAN_FRONTEND=noninteractive apt-get install -y --allow-change-held-packages "kubelet=${TARGET}-1.1" "kubectl=${TARGET}-1.1"
systemctl daemon-reload
systemctl restart kubelet
systemctl is-active --quiet kubelet
[ "$(kubelet --version)" = "Kubernetes v${TARGET}" ]
'''
    return with_values(script, NODE=node, TARGET=target, MINOR=minor)


######################################################################################################################################################
# update_nodes 関数
# 制御ノードから1台ずつkubeadm・drain・runtime・kubelet・Readyを確認する。
######################################################################################################################################################
def update_nodes(settings, state, plan, save):
    old, new = plan['before_lock'], plan['target_lock']
    change_kube = old['kubernetes']['version'] != new['kubernetes']['version']
    change_runtime = old['runtime_binaries'] != new['runtime_binaries']
    if not change_kube and not change_runtime:
        return
    remote = Remote(settings)
    for node in NODES:
        record = plan.setdefault('nodes', {}).setdefault(node, {})
        if record.get('complete'):
            continue
        ceph(remote)
        if node == 'ubuntu-101':
            from maintenance.control_watch_setup import planned
            planned(remote, record, save)
        if change_kube and not record.get('kubeadm'):
            result = remote.run(node, kubernetes_script(node, new['kubernetes']['version'], 'kubeadm'), timeout=3600)
            if node == 'ubuntu-101' and result.stdout.splitlines().count(b'kubeconfig-drift') == 1:
                from core.automation_runtime import stop_message
                stop_message('警告: kubeconfigを保全しました。管理用の接続設定を手動で更新してください')
            record['kubeadm'] = True
            save()
        if not drain_node(node, record, save, scheduled=False):
            raise SetupError('nodeのPod退避が完了していません')
        if change_runtime and not record.get('runtime'):
            from versions.containerd_upgrade import install_script
            remote.run(node, install_script(node, old['versions']['containerd'], new['versions']['containerd']), timeout=1800)
            record['runtime'] = True
            save()
        if change_kube:
            remote.run(node, kubernetes_script(node, new['kubernetes']['version'], 'kubelet'), timeout=1800)
        apps.kubectl('wait', '--for=condition=Ready', 'node/' + node, '--timeout=900s')
        actual = apps.resource('node', node)['status']['nodeInfo']['kubeletVersion']
        if actual != 'v' + new['kubernetes']['version']:
            raise SetupError('更新後のkubelet版が一致しません')
        apps.kubectl('uncordon', node)
        if node == 'ubuntu-101':
            planned(remote, record, save, finish=True)
        record['complete'] = True
        save()


######################################################################################################################################################
# update_tools 関数
# 検証済みの実行ファイルだけを利用者のbinへ配置し、archiveの任意パスは展開しない。
######################################################################################################################################################
def update_tools(lock, folder):
    tools = lock.get('upgrade_artifacts', {}).get('tools', {})
    destination = Path.home() / '.local/bin'
    destination.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.environ['PATH'] = str(destination) + os.pathsep + os.environ.get('PATH', '')
    for name, item in tools.items():
        if name not in ('helm', 'yq', 'kubeseal', 'argocd', 'kubeconform', 'actionlint'):
            raise SetupError('更新する道具が許可範囲外です')
        raw = verified_artifact(item, folder, name + '.download')
        if item.get('member'):
            with tarfile.open(fileobj=io.BytesIO(raw), mode='r:gz') as archive:
                member = archive.getmember(item['member'])
                if not member.isfile() or member.size > 256 * 1024 * 1024:
                    raise SetupError('archive内の実行ファイルが不正です')
                raw = archive.extractfile(member).read()
        target = destination / name
        if target.is_symlink():
            raise SetupError('道具の配置先がリンクです')
        private_write(target, raw)
        target.chmod(0o700)
        actual = command([str(target), *item['version_args']], timeout=30).stdout.decode()
        if not re.search(r'(?<![0-9.])' + re.escape(item['version'].removeprefix('v')) + r'(?![0-9.])', actual):
            raise SetupError('配置した道具の実際の版が一致しません')


######################################################################################################################################################
# update_dependencies 関数
# 管理用Python環境、collectionを、承認済みの配布物で更新する。
######################################################################################################################################################
def update_dependencies(settings, plan, folder):
    old, lock = plan['before_lock'], plan['target_lock']
    packages = lock.get('upgrade_artifacts', {}).get('packages', {})
    constraints = folder / 'python-constraints.txt'
    private_write(constraints, 'ansible-core==' + lock['versions']['ansible_core'] + '\n')
    for name in ('ansible', 'ansible_core', 'pre_commit'):
        if old['versions'].get(name) == lock['versions'][name]:
            continue
        records = packages.get('versions/' + name, {})
        if not records:
            raise SetupError('Python更新の配布物が不足しています')
        for filename, item in records.items():
            verified_artifact(item, folder, filename)
        distributions = [folder / filename for filename in records if filename.endswith('.whl')]
        if len(distributions) != 1:
            raise SetupError('Python更新のwheelを一意に選べません')
        if name == 'ansible_core':
            command(['pipx', 'inject', '--force', 'ansible', str(distributions[0])], timeout=1800)
        else:
            command(['pipx', 'install', '--force', '--pip-args=--constraint ' + str(constraints), str(distributions[0])], timeout=1800)
    if any(old['versions'][name] != lock['versions'][name] for name in ('ansible', 'ansible_core')):
        observed = command(['pipx', 'runpip', 'ansible', 'list', '--format=json']).stdout
        installed = {row['name'].lower(): row['version'] for row in json.loads(observed)}
        if installed.get('ansible') != lock['versions']['ansible'] or installed.get('ansible-core') != lock['versions']['ansible_core']:
            raise SetupError('Ansibleとansible-coreの実際の版が採用値と一致しません')
    if old['versions']['pre_commit'] != lock['versions']['pre_commit']:
        actual = command(['pre-commit', '--version']).stdout.decode().strip()
        if actual != 'pre-commit ' + lock['versions']['pre_commit']:
            raise SetupError('pre-commitの実際の版が採用値と一致しません')
    for name in ('ansible.posix', 'community.general'):
        if old.get('extra', {}).get(name) == lock['extra'][name]:
            continue
        item = packages.get('extra/' + name, {}).get('collection')
        if not item:
            if 'extra' not in old:
                continue
            raise SetupError('collectionの更新配布物が不足しています')
        filename = name + '.tar.gz'
        verified_artifact(item, folder, filename)
        command(['ansible-galaxy', 'collection', 'install', '--force', str(folder / filename)], timeout=1800)


######################################################################################################################################################
# update_platform 関数
# CalicoとArgo CDを固定した配布物から反映し、後続へ進む前に稼働を待つ。
######################################################################################################################################################
def update_platform(plan, folder, settings):
    old, lock = plan['before_lock'], plan['target_lock']
    artifacts = lock.get('upgrade_artifacts', {})
    if old['versions']['calico'] != lock['versions']['calico']:
        from network import calico_pools
        cidr = settings['kubernetes']['pod_network_cidr']
        calico_pools.verify(cidr, apps.resource)
        raw = verified_artifact(artifacts['calico'], folder, 'calico.yaml')
        apps.kubectl('apply', '-f', '-', data=raw)
        for kind, name in (('daemonset', 'calico-node'), ('deployment', 'calico-kube-controllers')):
            apps.kubectl('-n', 'kube-system', 'patch', kind + '/' + name, '--type=strategic', '--patch-file', str(apps.ROOT / 'platforms/kubernetes/apps' / ('kube-proxy' if name == 'kube-proxy' else 'calico') / (name + '-resources.yml')))
        apps.kubectl('-n', 'kube-system', 'rollout', 'status', 'daemonset/calico-node', '--timeout=900s')
        apps.kubectl('-n', 'kube-system', 'rollout', 'status', 'deployment/calico-kube-controllers', '--timeout=900s')
        calico_pools.verify(cidr, apps.resource)
    if old['versions']['argocd_chart'] != lock['versions']['argocd_chart']:
        verified_artifact(artifacts['argocd_chart'], folder, 'argocd.tgz')
        command(['helm', 'upgrade', 'argocd', str(folder / 'argocd.tgz'), '-n', 'argocd', '-f', str(ROOT / 'platforms/kubernetes/apps/argo-cd/argo-cd-custom.yml'), '--wait', '--timeout', '15m'], timeout=1200)
    if old['versions']['metallb_chart'] != lock['versions']['metallb_chart']:
        verified_artifact(artifacts['metallb_chart'], folder, 'metallb.tgz')
        command(['helm', 'upgrade', 'metallb', str(folder / 'metallb.tgz'), '-n', 'metallb-system', '-f', str(ROOT / 'platforms/kubernetes/apps/metallb/helm/metallb-custom.yml'), '--wait', '--timeout', '15m'], timeout=1200)


######################################################################################################################################################
# update_rook_material 関数
# 同じ外部Cephへ接続する確認済みscriptを再生成し、Secretの値を引数へ出さずに取り込む。
######################################################################################################################################################
def update_rook_material(settings, state, plan):
    if plan['before_lock']['versions']['rook_chart'] == plan['target_lock']['versions']['rook_chart']:
        return
    from orchestrate import rook_material
    rook_material(settings, Path.home(), state, upgrade=True)
    lock = plan['target_lock']['rook_scripts']
    path = apps.ROOT / 'platforms/setup/rook-reviewed' / lock['version'] / 'import-external-cluster.sh'
    if path.is_symlink() or hashlib.sha256(path.read_bytes()).hexdigest() != lock['sha256']['import-external-cluster.sh']:
        raise SetupError('Rook importの承認済みchecksumが一致しません')
    script = '''set -euo pipefail
source platforms/setup/rook-ceph-env.sh
kubectl() {
    case " $* " in
        *" create secret "*|*" patch secret "*) printf '%s\\0' "$@" | python3 platforms/setup/lib/private_kubectl.py ;;
        *) command kubectl "$@" ;;
    esac
}
export -f kubectl
bash "$IMPORT_SCRIPT"
python3 platforms/setup/lib/normalize_rook_secrets.py --env-file platforms/setup/rook-ceph-env.sh --namespace rook-ceph-external
'''
    command(['bash', '-s'], data=with_values(script, IMPORT_SCRIPT=str(path)).encode(), cwd=apps.ROOT, timeout=1200)


######################################################################################################################################################
# update_applications 関数
# 承認commitへ手動同期し、DBから順に稼働を確認する。公開用replicaは最後の復帰まで0を保つ。
######################################################################################################################################################
def update_applications(settings, plan, save):
    from maintenance.optional_services import filter_documents; from maintenance.optional_services import enabled
    documents = []
    for stage in (1, 2, 3):
        path = apps.ROOT / 'platforms/kubernetes' / f'argo-cd-apps-deployment{stage}.yml'
        documents.extend(yaml.safe_load_all(path.read_text(encoding='utf-8')))
    prepared = [argocd_apply.prepare(doc, plan['commit']) for doc in filter_documents(documents, enabled(settings)) if doc]
    argocd_apply.prepare_workers()
    kubeconfig = yaml.safe_load(apps.kubectl('config', 'view', '--raw', '--minify').stdout)
    for context in kubeconfig['contexts']:
        context['context']['namespace'] = 'argocd'
    config_path = Path.home() / '.local/state/linux-setup/upgrades' / plan['run'] / 'argocd-kubeconfig'
    private_write(config_path, yaml.safe_dump(kubeconfig))
    order = {name: index for index, name in enumerate(('namespaces', 'csi-driver-smb', 'sealed-secrets', 'rook-release', 'storages', 'metallb', 'coredns', 'mariadb-phpmyadmin', 'homepage', 'navidrome', 'minecraft', 'monitoring', 'monitoring-rules', 'cloudflare'))}
    for project, app in sorted(prepared, key=lambda pair: order[pair[1]['metadata']['name']]):
        name = app['metadata']['name']
        plan['current_application'] = name
        save()
        plan.setdefault('applications', [])
        if name in argocd_apply.CHARTS:
            argocd_apply.verify_chart(app, plan['target_lock'])
        else:
            app['spec'].setdefault('syncPolicy', {}).pop('automated', None)
        apps.kubectl('apply', '-f', '-', data=yaml.safe_dump_all([project, app], sort_keys=False).encode())
        command(['argocd', 'app', 'sync', name, '--core', '--app-namespace', 'argocd', '--timeout', '900'], env={'KUBECONFIG': str(config_path)}, timeout=1000)
        command(['argocd', 'app', 'wait', name, '--core', '--sync', '--health', '--timeout', '900'], env={'KUBECONFIG': str(config_path)}, timeout=1000)
        if name == 'rook-release':
            apps.kubectl('apply', '-f', str(ROOT / 'platforms/kubernetes/apps/rook-ceph/ceph-csi-custom.yml'))
        current = apps.resource('application', name, 'argocd')
        if current.get('status', {}).get('sync', {}).get('status') != 'Synced' or current.get('status', {}).get('health', {}).get('status') != 'Healthy':
            raise SetupError('更新したApplicationの稼働を確認できません')
        if name not in plan['applications']:
            plan['applications'].append(name)
        save()
    plan.pop('current_application', None)
    save()
