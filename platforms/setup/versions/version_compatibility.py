######################################################################################################################################################
# ファイル   : version_compatibility.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""版候補の対応範囲と、Minecraftの系列変更に必要な確認を検査する。"""
import re

from versions.version_sources import release_key
from security.ssh_keys import SetupError



MINECRAFT_COMPONENTS = ('bungeecord', 'geyser', 'floodgate', 'viaversion', 'luckperms-bukkit', 'luckperms-bungee', 'bluemap', 'chunky', 'lunachat', 'paper-api', 'mockbukkit', 'plugin-api', 'datapack', 'java')


######################################################################################################################################################
# chart_kubernetes 関数
# chartが公表する比較式を照合し、解釈できない式は合格とせず確認待ちにする。
######################################################################################################################################################
def chart_kubernetes(expression, version):
    if not expression:
        return None
    current = release_key(version)
    alternatives = []
    for branch in expression.split('||'):
        tokens = re.findall(r'(>=|<=|>|<|=)?\s*(\d+\.\d+(?:\.\d+)?)(?:-0)?', branch)
        remainder = re.sub(r'(>=|<=|>|<|=)?\s*\d+\.\d+(?:\.\d+)?(?:-0)?', '', branch)
        if remainder.strip(' ,') or not tokens:
            return None
        matches = []
        for operator, number in tokens:
            wanted = release_key(number)
            wanted += (0,) * (3 - len(wanted))
            matches.append({'': current == wanted, '=': current == wanted, '>': current > wanted, '>=': current >= wanted, '<': current < wanted, '<=': current <= wanted}[operator])
        alternatives.append(all(matches))
    return any(alternatives)


######################################################################################################################################################
# verify_ranges 関数
# KubernetesとRookの飛越し、Kubernetesの対応範囲外を拒否する。
######################################################################################################################################################
def verify_ranges(before, target):
    old = release_key(before['kubernetes']['version'])
    new = release_key(target['kubernetes']['version'])
    if new < old or new[0] != old[0] or new[1] > old[1] + 1:
        raise SetupError('Kubernetesは同じmajorでminorを1つずつ上げてください')
    if target['kubernetes']['version_minor'] != '.'.join(map(str, new[:2])) or target['kubernetes']['package_version'] != target['kubernetes']['version'] + '-1.1':
        raise SetupError('Kubernetesの版と配布package版が一致しません')
    old_rook, new_rook = (release_key(item['versions']['rook_chart']) for item in (before, target))
    if new_rook < old_rook or new_rook[0] != old_rook[0] or new_rook[1] > old_rook[1] + 1:
        raise SetupError('Rookは同じmajorでminorを1つずつ上げてください')
    constraints = target['compatibility'].get('constraints', {})
    required = {'calico', 'rook', 'helm', 'ceph_csi', 'argocd_runtime', 'containerd', 'monitoring', 'metallb', 'sealed_secrets', 'smb'}
    if set(constraints) != required:
        raise SetupError('必要な公式対応範囲が不足しています')
    for name, rule in constraints.items():
        if not rule.get('source', '').startswith('https://') or new[:2] < release_key(rule['minimum']) or new[:2] > release_key(rule['maximum']):
            raise SetupError('公式対応範囲の外です: ' + name)
    return True


######################################################################################################################################################
# verify 関数
# 各部品の対応表が採用版と同一であることと、Paper系列変更の全根拠を確認する。
######################################################################################################################################################
def verify(before, target):
    verify_ranges(before, target)
    if target['rook_scripts']['version'] != target['versions']['rook_chart'] or target['rook_scripts'].get('reviewed_at') == 'pending-review':
        raise SetupError('Rookの配布scriptの変更が未確認です')
    for name, rule in target['compatibility']['constraints'].items():
        pointer = rule['component']
        actual = target
        for key in pointer:
            actual = actual[key]
        if str(actual) != rule['reviewed_version']:
            raise SetupError('新しい部品の公式対応範囲を確認してください: ' + name)
    reviewed = target['compatibility'].get('reviewed_components', {})
    combinations = {
        'runtime-runc': (before['runtime_binaries'], target['runtime_binaries']),
        'ansible-python': ({key: before['versions'][key] for key in ('ansible', 'ansible_core')}, {key: target['versions'][key] for key in ('ansible', 'ansible_core')}),
        'database-mariadb': ({key: before['images'][key]['pinned'] for key in ('mariadb:latest',)}, {key: target['images'][key]['pinned'] for key in ('mariadb:latest',)})
    }
    for name, item in target['minecraft'].items():
        if name != 'paper':
            combinations['minecraft-' + name] = (before['minecraft'].get(name), item)
    for name, (old, new) in combinations.items():
        if old != new:
            evidence = reviewed.get(name, {})
            if evidence.get('components') != new or evidence.get('supported') is not True or not evidence.get('source', '').startswith('https://'):
                raise SetupError('関連する部品の対応が未確認です: ' + name)
    previous = before['minecraft']['paper']['version']
    paper = target['minecraft']['paper']['version']
    if paper != previous:
        evidence = target['compatibility'].get('minecraft', {})
        if set(evidence) != set(MINECRAFT_COMPONENTS):
            raise SetupError('Paperの新しい系列と全関連部品の対応が未確認です')
        for name, record in evidence.items():
            if record.get('paper') != paper or record.get('supported') is not True or not record.get('source', '').startswith('https://'):
                raise SetupError('Paperの対応が未確認です: ' + name)
            if name in target['minecraft']:
                component = target['minecraft'][name]
                identity = {'version': component.get('version'), 'build': component.get('build'), 'sha256': component['sha256']}
            else:
                keys = {'paper-api': 'paper-api', 'mockbukkit': 'maven-mockbukkit-' + target['extra']['mockbukkit-family'], 'plugin-api': 'mockbukkit-family', 'datapack': 'datapack-format-int', 'java': 'java'}
                identity = {'value': target['extra'][keys[name]]}
            if record.get('component') != identity:
                raise SetupError('Paperの対応資料が採用する関連部品と一致しません: ' + name)
    return True
