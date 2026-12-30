######################################################################################################################################################
# ファイル   : test_calico_pools.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""通常用と管理用の割当て、送信元と受信側の境界を確認する。"""
import copy
import ipaddress
import json
from pathlib import Path
import re
import sys
import unittest
from unittest.mock import Mock, patch

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
import proxmox
from network import calico_pools as pools
from network import homepage_network, public_network
from security import node_guard, node_guard_control
from validate.bootstrap import test_proxmox
from validate.network.test_public_security import allows

ROOT = Path(__file__).resolve().parents[4]
CIDR = '10.244.0.0/16'


######################################################################################################################################################
# permitted 関数
# 先頭から該当するIPv4の新規通信の規則を読む。
######################################################################################################################################################
def permitted(body, chain, source, destination, port, protocol='tcp', interface='cali0123'):
    rules = body.split(' chain ' + chain + ' {')[1].split('\n }')[0]
    for line in rules.splitlines()[1:]:
        if 'ip daddr ' not in line or 'meta skuid' in line:
            continue
        prefix, match = line.split('ip daddr ')
        if prefix.strip():
            network = re.fullmatch(r'iifname "cali\*" ip saddr (\S+)', prefix.strip())
            if not network or not interface.startswith('cali') or ipaddress.ip_address(source) not in ipaddress.ip_network(network[1]):
                continue
        target, suffix = re.fullmatch(r'(\{ [^}]+ \}|\S+) (.+)', match).groups()
        if not any(ipaddress.ip_address(destination) in ipaddress.ip_network(net) for net in target.strip(' {}').split(', ')):
            continue
        if 'dport' in suffix:
            proto, ports = suffix.split(' dport ')
            if proto != protocol:
                continue
            numbers = ports.removesuffix(' return').strip(' {}').split(', ')
            if not any(int(n.split('-')[0]) <= port <= int(n.split('-')[-1]) for n in numbers):
                continue
        if 'reject' in suffix:
            return False
        if suffix.endswith('return'):
            return True
        raise AssertionError(line)
    return True


######################################################################################################################################################
# receiver 関数
# PVEの管理元設定を模擬し、許可された送信元とポートを取り出す。
######################################################################################################################################################
def receiver(settings, name):
    start = proxmox.FIREWALL.index('management_allow()')
    stop = proxmox.FIREWALL.index('    cluster)\n', start)
    script = proxmox.FIREWALL[start:stop].rsplit('case', 1)[0]
    result = test_proxmox.shell(
        script.replace('>/dev/null', ''), 'ufw() { changed ufw "$@"; }\nallow() { ufw allow proto "$1" from "$LAN" to any port "$2"; }\n',
        ROLE='cluster' if name in ('pve-01', 'pve-02', 'pve-03') else 'physical', LAN=settings['network']['lan_cidr'],
        MANAGEMENT=node_guard_control.management_sources(settings), WEB_SOURCES=node_guard_control.web_sources(settings, name)
    )
    if result.returncode:
        raise AssertionError(result.stderr)
    return re.findall(r'ufw allow proto tcp from (\S+) to any port (\d+)', result.stdout)


######################################################################################################################################################
# deployment 関数
# 登録したPodと同じ構造にする。
######################################################################################################################################################
def deployment(name):
    file = 'cloudflare' if name == 'cloudflare' else 'homepage'
    path = ROOT / 'platforms/kubernetes/apps' / file / (file + '-deployment.yml')
    return next(doc for doc in yaml.safe_load_all(path.read_text(encoding='utf-8')) if doc['metadata']['name'] == name)


######################################################################################################################################################
# admission_value 関数
# 受付条件で使う演算だけを模擬し、未対応の式は試験失敗にする。
######################################################################################################################################################
def admission_value(expression, **context):
    import ast
    import operator
    compare = {ast.In: lambda a, b: a in b, ast.Eq: operator.eq, ast.NotEq: operator.ne, ast.Gt: operator.gt, ast.LtE: operator.le}

    ##################################################################################################################################################
    # read 関数
    # 生成された式を検査用の辞書に適用する。
    ##################################################################################################################################################
    def read(node):
        if isinstance(node, ast.Constant):
            return node.value
        if isinstance(node, ast.Name):
            return context[node.id]
        if isinstance(node, ast.Attribute):
            return read(node.value)[node.attr]
        if isinstance(node, ast.Subscript):
            return read(node.value)[read(node.slice)]
        if isinstance(node, ast.List):
            return [read(value) for value in node.elts]
        if isinstance(node, ast.BoolOp):
            return (all if isinstance(node.op, ast.And) else any)(read(value) for value in node.values)
        if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.Not):
            return not read(node.operand)
        if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
            return read(node.left) + read(node.right)
        if isinstance(node, ast.Compare):
            return compare[type(node.ops[0])](read(node.left), read(node.comparators[0]))
        if isinstance(node, ast.Call):
            if isinstance(node.func, ast.Name):
                if node.func.id == 'has':
                    field = node.args[0]
                    return field.attr in read(field.value)
                if node.func.id == 'size':
                    return len(read(node.args[0]))
            else:
                source = read(node.func.value)
                if node.func.attr == 'exists':
                    for value in source:
                        context[node.args[0].id] = value
                        if read(node.args[1]):
                            return True
                    return False
                if node.func.attr == 'startsWith':
                    return source.startswith(read(node.args[0]))
                if node.func.attr == 'matches':
                    return bool(re.fullmatch(read(node.args[0]), source))
        raise AssertionError('未対応の受付条件')

    context.update(false=False, true=True)
    code = re.sub('!(?!=)', ' not ', expression.replace('&&', ' and ').replace('||', ' or ')).strip()
    return read(ast.parse(code, mode='eval').body)


######################################################################################################################################################
# PoolTestsクラス
# プールと経路を同時に検査する。
######################################################################################################################################################
class PoolTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_createメソッド
    # 通常用と専用が元の範囲に収まり、初回の起動までに確定する。
    ##################################################################################################################################################
    def test_create(self):
        for cidr in (CIDR, '172.20.4.0/22'):
            expected = pools.pools(cidr)
            first, second = [ipaddress.ip_network(row['cidr']) for row in expected.values()]
            self.assertFalse(first.overlaps(second))
            self.assertTrue(all(net.subnet_of(ipaddress.ip_network(cidr)) for net in (first, second)))
            self.assertEqual(second.prefixlen, 28)
            self.assertEqual(expected[pools.PRIVATE]['blockSize'], 29)
            self.assertEqual(expected[pools.PRIVATE]['assignmentMode'], 'Manual')
            self.assertEqual(expected[pools.PRIVATE]['allowedUses'], ['Workload'])
            for entry in expected.values():
                self.assertEqual((entry['vxlanMode'], entry['ipipMode'], entry['natOutgoing']), ('Always', 'Never', True))
        for invalid in ('10.0.0.0/23', '10.0.0.1/16', 'fd00::/64'):
            with self.assertRaises(ValueError):
                pools.pools(invalid)
        rows, calls, policies = [], [], []
        manifest = b'kind: CustomResourceDefinition\nmetadata: {name: ippools.crd.projectcalico.org}\n---\nkind: DaemonSet\n'

        ##############################################################################################################################################
        # run 関数
        # 既存プールの照合と変更の順を記録する。
        ##############################################################################################################################################
        def run(*args, data=None):
            calls.append(args[0])
            if args[:2] == ('get', 'crd'):
                return b'crd' if rows else b''
            if args[0] == 'get':
                return json.dumps(dict(items=rows))
            if args[0] == 'create':
                rows.append(json.loads(data))
            if data == manifest:
                self.assertEqual(len(rows), 2)
                self.assertEqual(pools.admission(), policies)
                policies.clear()
            elif args[0] == 'apply' and rows:
                policies.append(json.loads(data))
            return b''
        pools.install(CIDR, manifest, run)
        self.assertEqual(calls[-6:], ['create', 'create', 'get', 'apply', 'apply', 'apply'])
        pools.install(CIDR, manifest, run)
        self.assertEqual(calls.count('create'), 2)
        for field, value in [('cidr', CIDR), ('assignmentMode', 'Automatic'), ('natOutgoing', False), ('disabled', True)]:
            calls.clear()
            with patch.dict(rows[1]['spec'], {field: value}), self.assertRaises(ValueError):
                pools.install(CIDR, manifest, run)
            self.assertEqual(set(calls), {'get'})
        for bad in (rows[:1], rows + rows):
            with self.assertRaises(ValueError):
                pools.check(CIDR, bad)

    ##################################################################################################################################################
    # test_identityメソッド
    # 名前空間、別の所有者、別IP、偽装許可で専用プールを使わせない。
    ##################################################################################################################################################
    def test_identity(self):
        deployments, replicas, pods = [], [], []
        for index, (namespace, name) in enumerate(sorted(pools.APPS)):
            doc = deployment(name)
            self.assertTrue(pools.manifest_valid(doc))
            doc['metadata']['uid'] = name
            doc['spec']['replicas'] = 1
            deployments.append(doc)
            ref = dict(controller=True, kind='Deployment', name=name, uid=name)
            meta = dict(namespace=namespace, name=name, uid=name, ownerReferences=[ref])
            replicas.append(dict(metadata=meta))
            pod = copy.deepcopy(doc['spec']['template'])
            pod['metadata'].update(meta, ownerReferences=[dict(ref, kind='ReplicaSet')])
            pod['spec']['nodeName'] = 'ubuntu-201'
            pod['status'] = dict(podIP='10.244.128.' + str(index), conditions=[dict(type='Ready', status='True')])
            pods.append(pod)
        self.assertTrue(pools.allocation(CIDR, deployments, replicas, pods, opened=True))
        for phase in ('Failed', 'Succeeded'):
            old = copy.deepcopy(pods[0])
            old['metadata'].update(name='old', uid='old')
            old['status'].update(phase=phase, conditions=[])
            for rows in ([old, *pods], [*pods, old]):
                self.assertTrue(pools.allocation(CIDR, deployments, replicas, rows, opened=True))
            with patch.dict(old['status'], {'phase': phase}, clear=True):
                self.assertTrue(pools.allocation(CIDR, deployments, replicas, pods + [old], opened=True))
            self.assertFalse(pools.allocation(CIDR, deployments, replicas, [old, pods[1]], opened=True))
            for obj, key, value in [
                (old['metadata']['ownerReferences'][0], 'uid', 'wrong'), (old['metadata'], 'annotations', {}),
                (old['status'], 'phase', 'Running'), (old['status'], 'podIP', '10.244.1.2')
            ]:
                with patch.dict(obj, {key: value}), self.assertRaises(ValueError):
                    pools.allocation(CIDR, deployments, replicas, pods + [old], opened=True)
        with patch.dict(pods[0]['metadata'], deletionTimestamp='now'):
            self.assertFalse(pools.allocation(CIDR, deployments, replicas, pods, opened=True))
            with patch.dict(pods[1]['status'], podIP='10.244.1.2'), self.assertRaises(ValueError):
                pools.allocation(CIDR, deployments, replicas, pods, opened=True)
        with patch.dict(pods[0]['status'], {'phase': 'Pending'}, clear=True):
            self.assertFalse(pools.allocation(CIDR, deployments, replicas, pods, opened=True))
            with patch.dict(pods[0]['metadata']['ownerReferences'][0], uid='wrong'), self.assertRaises(ValueError):
                pools.allocation(CIDR, deployments, replicas, pods, opened=True)
        for obj, key, value in [
            (pods[0]['metadata']['ownerReferences'][0], 'uid', 'wrong'), (pods[0]['status'], 'podIP', '10.244.1.2'),
            (pods[1]['metadata'], 'annotations', {}), (pods[1]['spec'], 'nodeName', 'ubuntu-101'),
            (pods[1]['metadata']['annotations'], 'cni.projectcalico.org/allowedSourcePrefixes', '["0.0.0.0/0"]')
        ]:
            with patch.dict(obj, {key: value}), self.assertRaises(ValueError):
                pools.allocation(CIDR, deployments, replicas, pods, opened=True)
        other = dict(metadata=dict(namespace='other'), spec={}, status=dict(podIP='10.244.128.4'))
        with self.assertRaises(ValueError):
            pools.allocation(CIDR, deployments, replicas, pods + [other], opened=True)
        for key in (pools.ANNOTATION, 'cni.projectcalico.org/ipAddrs', 'cni.projectcalico.org/ipAddrsNoIpam'):
            self.assertFalse(pools.manifest_valid(dict(kind='Namespace', metadata=dict(annotations={key: pools.REQUEST}))))
        deployments[0]['spec']['replicas'] = 0
        pods[0]['metadata'].update(name=pools.PROBE, uid='check')
        pods[0]['metadata']['annotations']['linux-setup-purpose'] = 'boundary-check'
        pools.allocation(CIDR, deployments, replicas, pods, 'check')
        with self.assertRaises(ValueError):
            pools.allocation(CIDR, deployments, replicas, pods, 'wrong')

    ##################################################################################################################################################
    # test_snapshot_without_poolメソッド
    # プールの照合に頼らず退避し、解体時にはボリュームの確認を残す。
    ##################################################################################################################################################
    def test_snapshot_without_pool(self):
        from backup import backup_etcd
        store, remote = Mock(), Mock()
        remote.run.return_value.stdout = b'absent'
        remote.source.return_value = (['copy'], b'')
        pod = {
            'spec': {'nodeName': 'ubuntu-101'}, 'metadata': {'labels': {'component': 'etcd'}},
            'status': {'containerStatuses': [{'imageID': 'registry.k8s.io/etcd@sha256:' + 'a' * 64}]}
        }
        with patch.object(backup_etcd, 'resource', return_value=pod) as get, patch.object(backup_etcd, 'kubectl') as command:
            command.return_value.stdout = b'{"revision": 7, "totalKey": 1}'
            with patch.object(backup_etcd.encryption_backup, 'export'), patch.object(pools, 'verify', side_effect=AssertionError):
                result = backup_etcd.export(store, remote, 'snapshot', {'kubernetes': {'pod_network_cidr': CIDR}})
            self.assertEqual(CIDR, result['pod_cidr'])
            get.assert_called_once_with('pod', 'etcd-ubuntu-101', 'kube-system')
            store.export.assert_called_once()
        script = (ROOT / 'platforms/setup/teardown/teardown.py').read_text(encoding='utf-8')
        self.assertNotIn('calico_pools', script)
        self.assertNotIn('ippools', script)
        self.assertIn('kubectl get pv', script)

    ##################################################################################################################################################
    # test_retryメソッド
    # 準備待ちの上限と違反時の即時停止を確認する。
    ##################################################################################################################################################
    def test_retry(self):
        from security.ssh_keys import SetupError
        with patch.object(pools.time, 'sleep') as sleep, patch.object(pools, 'inspect_live') as inspect:
            inspect.side_effect = [False, True]
            pools.live({}, 'uid')
            sleep.assert_called_once_with(5)
            inspect.assert_called_with({}, 'uid', opened=False)
            sleep.reset_mock()
            inspect.side_effect = SetupError('違反')
            with self.assertRaisesRegex(SetupError, '違反'):
                pools.live({})
            sleep.assert_not_called()
            inspect.side_effect = [False, False]
            with patch.object(pools.time, 'monotonic', side_effect=[0, 118, 120]), self.assertRaisesRegex(SetupError, '120'):
                pools.live({})
            sleep.assert_called_once_with(2)

    ##################################################################################################################################################
    # test_pod_requestsメソッド
    # 生成した受付条件で両プールの偽装、標準の配備と期限付き検査を模擬する。
    ##################################################################################################################################################
    def test_pod_requests(self):
        rules = pools.admission()[0]['spec']['validations']

        ##############################################################################################################################################
        # allows 関数
        # 実際の受付処理と同様に全条件の成立を求める。
        ##############################################################################################################################################
        def allows(kind, user, resource, previous=None):
            request = dict(resource=dict(resource=kind), namespace=ns, operation='UPDATE' if previous else 'CREATE', userInfo=dict(username=user, groups=['kubeadm:cluster-admins']))
            return all(admission_value(item['expression'], request=request, object=resource, oldObject=previous) for item in rules)
        for ns, app in sorted(pools.APPS):
            doc = deployment(app)
            pod = copy.deepcopy(doc['spec']['template'])
            pod['metadata']['ownerReferences'] = [dict(kind='ReplicaSet', name=app + '-test', controller=True)]
            controller = 'system:serviceaccount:kube-system:'
            self.assertTrue(allows('deployments', 'system:serviceaccount:argocd:argocd-application-controller', doc))
            self.assertFalse(allows('deployments', 'other', doc))
            replica = copy.deepcopy(doc)
            replica['metadata']['ownerReferences'] = [dict(kind='Deployment', name=app, controller=True)]
            self.assertTrue(allows('replicasets', controller + 'deployment-controller', replica))
            self.assertFalse(allows('replicasets', 'other', replica))
            revised = copy.deepcopy(doc)
            revised['spec']['replicas'] = 2
            self.assertTrue(allows('deployments', 'system:serviceaccount:argocd:argocd-application-controller', revised, doc))
            self.assertTrue(allows('deployments', controller + 'deployment-controller', doc, doc))
            self.assertFalse(allows('deployments', controller + 'deployment-controller', revised, doc))
            self.assertFalse(allows('deployments', 'other', revised, doc))
            self.assertTrue(allows('replicasets', controller + 'deployment-controller', replica, replica))
            self.assertFalse(allows('replicasets', 'other', replica, replica))
            changed = copy.deepcopy(pod)
            del changed['metadata']['annotations'][pools.ANNOTATION]
            self.assertFalse(allows('pods', 'other', changed, pod))
            self.assertTrue(allows('pods', controller + 'replicaset-controller', pod))
            for name in (pools.NORMAL, pools.PRIVATE):
                pod['metadata']['annotations'][pools.ANNOTATION] = json.dumps([name])
                self.assertFalse(allows('pods', 'other', pod))
                for kind, source in (('deployments', doc), ('replicasets', replica)):
                    candidate = copy.deepcopy(source)
                    candidate['spec']['template']['metadata']['annotations'][pools.ANNOTATION] = json.dumps([name])
                    self.assertFalse(allows(kind, 'other', candidate))
                    self.assertFalse(allows(kind, 'other', candidate, source))
                    if name == pools.NORMAL:
                        self.assertFalse(allows(kind, controller + 'deployment-controller', candidate))
            if ns == 'cloudflare':
                pod['metadata']['name'] = pools.PROBE
                pod['metadata']['annotations']['linux-setup-purpose'] = 'boundary-check'
                probe = dict(name='check', image='alpine/k8s@sha256:' + 'a' * 64, command=['sh', '-ec', 'sleep 900'])
                pod['spec'] = dict(restartPolicy='Never', activeDeadlineSeconds=900, automountServiceAccountToken=False, containers=[probe])
                self.assertTrue(allows('pods', 'kubernetes-admin', pod))
                self.assertFalse(allows('pods', 'other', pod))
                pod['spec']['activeDeadlineSeconds'] = 901
                self.assertFalse(allows('pods', 'kubernetes-admin', pod))

    ##################################################################################################################################################
    # test_admission_creatorsメソッド
    # 両名前空間で直接の作成や別プールの指定を拒否し、標準の配備経路を保つ。
    ##################################################################################################################################################
    def test_admission_creators(self):
        from network import public_security
        from confirmation.run.confirmation_criteria import EXPECTED
        keys = []

        ##############################################################################################################################################
        # response 関数
        # 実行権限の照会と両プールへの作成要求を区別する。
        ##############################################################################################################################################
        def response(*args, **kwargs):
            if args[0] == 'create':
                self.assertIn('--dry-run=server', args)
                values = json.loads(kwargs['data'])['metadata']['annotations']
                if pools.ANNOTATION in values:
                    keys.extend(json.loads(values[pools.ANNOTATION]))
                return Mock(returncode=1, stderr=pools.POLICY.encode())
            return Mock(returncode=1, stdout=b'no')
        with patch('apps.kubectl', side_effect=response) as request:
            self.assertEqual(EXPECTED['S08-05']['rejected'], public_security.admissions()['rejected'])
            self.assertEqual([pools.NORMAL, pools.PRIVATE], keys)
            self.assertEqual(2, sum('--subresource=exec' in call.args for call in request.call_args_list))
        with patch('apps.kubectl', return_value=Mock(returncode=1, stdout=b'', stderr=b'unavailable')):
            values = public_security.admissions()
            self.assertFalse(values['rejected'])
            self.assertTrue(values['unexpected_permissions'])
        rules = pools.admission()[0]['spec']['validations']
        pool, update, pod, template = [item['expression'] for item in rules]
        self.assertIn('oldObject.metadata.annotations', update)
        self.assertIn('activeDeadlineSeconds <= 900', pod)
        self.assertIn('kubeadm:cluster-admins', pod)
        self.assertIn(pools.PROBE, pod)
        self.assertIn('argocd:argocd-application-controller', template)
        self.assertIn('kube-system:deployment-controller', template)
        self.assertIn('object.metadata.ownerReferences.exists', template)
        actors = re.findall(r"request.userInfo.username == '([^']+)'", pod)
        self.assertEqual(actors, ['system:serviceaccount:kube-system:replicaset-controller', 'kubernetes-admin'])
        for namespace, app in pools.APPS:
            self.assertIn(f"request.namespace == '{namespace}' && object.metadata.labels['app'] == '{app}'", pod)
            self.assertIn(f"request.namespace == '{namespace}' && object.spec.template.metadata.labels['app'] == '{app}'", template)
            for pool_name in (pools.PRIVATE, pools.NORMAL):
                request = json.dumps([pool_name])
                self.assertNotIn(f'system:serviceaccount:{namespace}:default', actors)
                self.assertEqual(request in pool, pool_name == pools.PRIVATE)
                self.assertEqual(request in template, pool_name == pools.PRIVATE)
        role = dict(metadata=dict(name='writer'), rules=[dict(apiGroups=[''], resources=['pods'], verbs=['create'])])
        grant = dict(metadata=dict(name='grant'), roleRef=dict(kind='ClusterRole', name='writer'), subjects=[dict(kind='User', name='fixture')])
        for verb in ('get', 'create', '*'):
            role['rules'][0]['verbs'] = [verb]
            inventory = pools.creators(lambda kind, **kw: dict(items={'clusterroles': [role], 'rolebindings': [grant]}.get(kind, [])))
            for name in ('homepage', 'cloudflare'):
                self.assertEqual(len(inventory[name]), int(verb != 'get'))

    ##################################################################################################################################################
    # test_admissionメソッド
    # Podの作成と更新で直接のIP指定とほかの名前空間への割当てを拒否する。
    ##################################################################################################################################################
    def test_admission(self):
        policy, binding = pools.admission()
        self.assertEqual('ValidatingAdmissionPolicy', policy['kind'])
        self.assertEqual('ValidatingAdmissionPolicyBinding', binding['kind'])
        self.assertEqual(dict(policyName=policy['metadata']['name'], validationActions=['Deny']), binding['spec'])
        self.assertEqual('Fail', policy['spec']['failurePolicy'])
        rule, workloads = policy['spec']['matchConstraints']['resourceRules']
        self.assertEqual(workloads['resources'], ['replicasets', 'deployments'])
        self.assertEqual(['CREATE', 'UPDATE'], rule['operations'])
        self.assertEqual(['pods', 'namespaces'], rule['resources'])
        expression = policy['spec']['validations'][0]['expression']
        self.assertIn("request.namespace in ['cloudflare', 'homepage']", expression)
        self.assertIn("request.resource.resource == 'pods'", expression)
        self.assertIn(pools.REQUEST, expression)
        for key in ('ipAddrs', 'ipAddrsNoIpam', 'ipv4pools', 'ipv6pools', 'allowedSourcePrefixes'):
            self.assertIn('cni.projectcalico.org/' + key, expression)
        import apps
        from security.ssh_keys import SetupError
        settings = {'kubernetes': {'pod_network_cidr': CIDR}}
        for target, field, value in [
            (policy['spec'], 'failurePolicy', 'Ignore'),
            (policy['spec'], 'matchConditions', [{'expression': 'false'}]),
            (policy['spec']['matchConstraints'], 'namespaceSelector', {'matchLabels': {'only': 'some'}}),
            (binding['spec'], 'validationActions', ['Warn'])
        ]:
            with patch.dict(target, {field: value}), patch.object(pools, 'verify'), patch.object(apps, 'resource', side_effect=[policy, binding]):
                with self.assertRaises(SetupError) as stopped:
                    pools.live(settings)
                self.assertIn('受付', str(stopped.exception.__cause__))

    ##################################################################################################################################################
    # test_remove_workersメソッド
    # 管理元を戻す時に旧workerの8006だけを外し、消せなければ失敗させる。
    ##################################################################################################################################################
    def test_remove_workers(self):
        script = proxmox.FIREWALL.split('        old_web() {')[1].split('        management_allow 8006')[0]
        script = 'old_web() {' + script.replace('>/dev/null', '')
        stubs = """
ufw() {
    if [ "$1" = show ]; then
        if [ "$removed" -lt 2 ] || [ "$stale" = yes ]; then
            echo "ufw allow proto tcp from 192.0.2.7 to any port 8006 comment 'linux-setup-worker-8006'"
            echo 'ufw allow from 192.0.2.8 to any port 8006 proto tcp'
        fi
        echo 'ufw allow proto tcp from 192.0.2.8 to any port 22'
        echo 'ufw allow proto tcp from 192.0.2.50 to any port 8006'
    else
        changed "$@"
        removed=$((removed + 1))
    fi
}
removed=0
"""
        for mode in ('yes', 'no'):
            result = test_proxmox.shell(script, stubs, WEB_LEGACY='192.0.2.8 192.0.2.9', stale=mode)
            self.assertEqual(21 if mode == 'yes' else 0, result.returncode, result.stderr)
            self.assertEqual(2, result.stdout.count('delete allow'))
            for ip in ('192.0.2.7', '192.0.2.8'):
                self.assertIn('from ' + ip + ' to any port 8006', result.stdout)
            self.assertNotIn('port 22', result.stdout)
            self.assertNotIn('192.0.2.50', result.stdout)

    ##################################################################################################################################################
    # test_routesメソッド
    # 両workerの入口からSNAT後の受信規則まで、台帳の全経路を通す。
    ##################################################################################################################################################
    def test_routes(self):
        settings = test_proxmox.settings()
        network = settings['network']
        network.update(lan_cidr='192.0.2.0/24', gateway='192.0.2.254', dns_servers=['192.0.2.254'])
        network['service_ips']['minecraft_proxy'] = '192.0.2.80'
        settings['backup']['smb_server'] = '192.0.2.98'
        settings['smb'] = {'ip': '192.0.2.98'}
        targets = homepage_network.management_targets(settings)
        self.assertEqual(len(targets), 4)
        settings['security']['management_cidrs'] = ['192.0.2.50/32']
        rules = {row['ip']: receiver(settings, row['name']) for row in settings['nodes']['proxmox'][:5]}
        for address, entries in rules.items():
            for worker in ('192.0.2.8/32', '192.0.2.9/32'):
                self.assertEqual((worker, '8006') in entries, (address, 8006) in targets)
                self.assertNotIn((worker, '22'), entries)
        with patch.dict(settings['security'], management_cidrs=[]):
            entries = receiver(settings, 'pve-04')
            self.assertIn(('192.0.2.0/24', '8006'), entries)
            self.assertFalse(any(ip in ('192.0.2.8/32', '192.0.2.9/32') for ip, port in entries if port == '8006'))
            self.assertEqual('192.0.2.8 192.0.2.9', node_guard_control.legacy_web_sources(settings, 'pve-04'))
        with patch.object(homepage_network, 'management_targets', return_value=set()):
            self.assertEqual('', node_guard_control.web_sources(settings, 'pve-01'))
        from network import public_security
        remote = Mock()
        bodies = {}
        with patch.object(node_guard, 'gateway_mac', return_value='02:00:00:00:00:01'):
            for node in node_guard_control.NODES:
                bodies[node] = node_guard.rules(node_guard_control.configuration(settings, node), 1000)
        remote.run.side_effect = lambda name, *args, **kwargs: Mock(stdout=bodies[name].encode())
        with patch('core.operations_runtime.Remote', return_value=remote):
            facts = public_security.forwarding(settings)
            import hashlib
            hashes = {key: hashlib.sha256(value.encode()).hexdigest() for key, value in bodies.items()}
            self.assertEqual(dict(output_changes=0, controller_changes=0, ipv6_changes=0, guard_differences=[], rules=hashes), facts)
            bodies['ubuntu-201'] = bodies['ubuntu-201'].replace('tcp dport 8006 return', 'tcp dport 8007 return')
            self.assertEqual(['ubuntu-201'], public_security.forwarding(settings)['guard_differences'])
            from confirmation.run.confirmation_infrastructure import ORIGINS
            ledger = {key: dict(origin='https://192.0.2.' + str(i) + ':8006') for i, key in enumerate(ORIGINS, 1)}
            pod = '10.244.128.2'
            line = 'src=10.244.128.2 dst=192.0.2.1 sport=12345 dport=8006 src=192.0.2.1 dst=192.0.2.8 sport=8006 dport=12345 [ASSURED]'
            remote.run.side_effect = None
            remote.run.return_value.stdout = (line + '\n' + line.replace('[ASSURED]', '[UNREPLIED]').replace('192.0.2.1 ', '192.0.2.2 ')).encode()
            settings['kubernetes']['pod_network_cidr'] = CIDR
            sample = public_security.translations(settings, 'ubuntu-201', pod, ledger)
            self.assertEqual({'translations': {ORIGINS[0]: ['192.0.2.8']}}, sample)
            from network.homepage_public import load
            registered = load(ROOT)['routes']
            self.assertEqual(sample, public_security.translations(settings, 'ubuntu-201', pod, registered))
            addresses = homepage_network.physical(settings)
            remote.run.return_value.stdout = line.replace('192.0.2.1 ', addresses['pve-04.server.com'] + ' ').encode()
            self.assertEqual({'translations': {ORIGINS[1]: ['192.0.2.8']}}, public_security.translations(settings, 'ubuntu-201', pod, registered))
            with self.assertRaises(ValueError):
                public_security.translations(settings, 'ubuntu-201', '10.244.0.1', ledger)
            remote.hosts = {host['name']: host for host in settings['nodes']['proxmox']}
            screens = {key: dict(http=200, screen=key, credentials_sent=0) for key in ORIGINS}
            remote.run.reset_mock()
            remote.run.side_effect = [Mock(stdout=json.dumps(screens).encode()), Mock(stdout=b'')] + [Mock(stdout=b'::ffff:192.0.2.8')] * 3
            row = dict(ip=pod, uid='a', expected_uid='a', owner_uid='b', expected_owner='b')
            self.assertEqual(screens, public_security.responses(settings, 'ubuntu-201', row, registered))
            self.assertEqual(['pve-01', 'pve-04', 'pve-05'], [call.args[0] for call in remote.run.call_args_list[2:]])
            self.assertEqual(dict.fromkeys(ORIGINS[:3], '192.0.2.8'), row['received'])
            self.assertEqual(0, row['credentials_sent'])
        policies = public_network.policies(settings)
        edge = yaml.safe_load((ROOT / 'platforms/kubernetes/apps/cloudflare/public-egress.yml').read_text(encoding='utf-8'))
        edge['spec']['egress'][2:-1] = homepage_network.destinations(settings, ROOT)
        policies.append(edge)
        source = '10.244.128.2'
        for worker in settings['nodes']['workers']:
            config = node_guard_control.configuration(settings, worker['name'])
            with patch.object(node_guard, 'gateway_mac', return_value='02:00:00:00:00:01'):
                body = node_guard.rules(config, 1000)
            for namespace, app in pools.APPS:
                for address, port in targets:
                    self.assertTrue(allows(policies, 'egress', namespace, app, '', '', address, port))
                    self.assertTrue(permitted(body, 'forward', source, address, port))
                    snat = worker['ip'] if pools.pools(CIDR)[pools.PRIVATE]['natOutgoing'] else source
                    if address in rules:
                        self.assertIn((snat + '/32', str(port)), rules[address])
                    self.assertFalse(permitted(body, 'output', worker['ip'], address, port))
                    self.assertFalse(permitted(body, 'forward', '10.244.0.5', address, port))
                    self.assertFalse(permitted(body, 'forward', source, address, port, interface='eth0'))
                    self.assertFalse(permitted(body, 'forward', source, address, port, 'udp'))
                    self.assertFalse(permitted(body, 'forward', source, address, 80 if port == 8006 else 8006))
                    other = allows(policies, 'egress', namespace, 'other', '', '', address, port)
                    self.assertFalse(other and permitted(body, 'forward', '10.244.0.5', address, port))
                for address in ('192.0.2.2', '192.0.2.3', '192.0.2.254', '192.0.2.99'):
                    for port in (22, 80, 8006):
                        self.assertFalse(permitted(body, 'forward', source, address, port))
                for key, (dest, labels, port) in homepage_network.PODS.items():
                    self.assertTrue(allows(policies, 'egress', namespace, app, dest, labels, '10.244.1.2', port), key)
                    self.assertTrue(permitted(body, 'forward', source, '10.244.1.2', port))
                    if key != 'homepage_settings' or namespace != 'homepage':
                        self.assertTrue(allows(policies, 'ingress', dest, labels, namespace, app, source, port), key)
            self.other_routes(body, policies, edge, worker['ip'])

    ##################################################################################################################################################
    # other_routesメソッド
    # DNS、外部Web、音楽・退避用SMB、監視、通知とTunnelの通信を照合する。
    ##################################################################################################################################################
    def other_routes(self, body, policies, edge, node):
        for namespace, app in (*pools.APPS, ('homepage', 'homepage'), ('navidrome', 'navidrome')):
            for protocol in ('TCP', 'UDP'):
                self.assertTrue(allows(policies, 'egress', namespace, app, 'kube-system', {'k8s-app': 'kube-dns'}, '10.244.1.3', 53, protocol))
                self.assertTrue(permitted(body, 'forward', '10.244.1.3', '192.0.2.254', 53, protocol.lower()))
        for rule in (edge['spec']['egress'][1], edge['spec']['egress'][-1]):
            for peer in rule['to']:
                net = ipaddress.ip_network(peer['ipBlock']['cidr'])
                if net.version == 4:
                    for entry in rule['ports']:
                        address, port, protocol = str(net[0]), entry['port'], entry['protocol']
                        self.assertTrue(allows(policies, 'egress', 'cloudflare', 'cloudflare', '', '', address, port, protocol))
                        self.assertTrue(permitted(body, 'forward', '10.244.128.2', address, port, protocol.lower()))
        for namespace, app in [('homepage', 'homepage-information'), ('navidrome', 'navidrome'), ('monitoring', 'alertmanager')]:
            self.assertTrue(allows(policies, 'egress', namespace, app, '', '', '1.1.1.1', 443))
            self.assertTrue(permitted(body, 'forward', '10.244.0.2', '1.1.1.1', 443))
        for start, end, port in [('homepage', 'homepage-information', 9000), ('homepage', 'homepage-information', 9001), ('homepage-information', 'cloudflare', 2000)]:
            dest = 'cloudflare' if end == 'cloudflare' else 'homepage'
            self.assertTrue(allows(policies, 'egress', 'homepage', start, dest, end, '10.244.128.2', port))
            self.assertTrue(allows(policies, 'ingress', dest, end, 'homepage', start, '10.244.1.3', port))
            self.assertTrue(permitted(body, 'forward', '10.244.1.3', '10.244.128.2', port))
        for port in (9100, 10250, 6443):
            self.assertTrue(permitted(body, 'forward', '10.244.1.3', node, port))
        self.assertTrue(permitted(body, 'output', node, '192.0.2.98', 445))
        self.assertTrue(permitted(body, 'output', node, '1.1.1.1', 443))
        for port in (3300, 6789, 6800, 7568):
            self.assertTrue(permitted(body, 'output', node, '192.0.2.1', port))

    ##################################################################################################################################################
    # test_clusterメソッド
    # 復元したAPIでも元のPod範囲と両プールの一致を要求する。
    ##################################################################################################################################################
    def test_cluster(self):
        from backup import backup_etcd
        rows = [dict(metadata=dict(name=name), spec=spec) for name, spec in pools.pools(CIDR).items()]
        proxy = dict(data={'config.conf': json.dumps(dict(clusterCIDR=CIDR))})
        pools.verify(CIDR, Mock(side_effect=[proxy, dict(items=rows)]))
        with self.assertRaises(ValueError):
            pools.verify(CIDR, Mock(side_effect=[dict(data={'config.conf': 'clusterCIDR: 10.244.0.0/17'})]))
        for data in (rows, rows[:1]):
            responses = [Mock(stdout=json.dumps(value)) for value in (proxy, dict(items=data))]
            with patch.object(backup_etcd, 'kubectl', side_effect=responses) as command:
                if len(data) == 2:
                    backup_etcd.verify_pools('linux-restore-fixture', 'etcd-check', CIDR)
                else:
                    with self.assertRaises(ValueError):
                        backup_etcd.verify_pools('linux-restore-fixture', 'etcd-check', CIDR)
                for call in command.call_args_list:
                    self.assertIn('--server=https://127.0.0.1:6443', call.args)
                    self.assertEqual(call.args[:4], ('-n', 'linux-restore-fixture', 'exec', 'etcd-check'))
