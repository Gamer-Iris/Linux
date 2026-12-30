######################################################################################################################################################
# ファイル   : transient_settings.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""使い終えた構築用認証だけを原本から消し、他の設定と証跡の照合を保つ。"""
import hashlib
import json
import os
from pathlib import Path

import yaml
from core.automation_runtime import private_write
from security.ssh_keys import SetupError



APP_FIELDS = {'tailscale.auth_key', 'cloudflare.api_token'}
FIELDS = APP_FIELDS | {'github.token', 'github.deploy_key_token', 'github.renovate_token'}
PROOFS = ('apps-ready', 'operations-ready', 'restore-verified.json', 'publish-rehearsed.json', 'production-published.json')


######################################################################################################################################################
# equivalent 関数
# 構築用の認証以外は、書式を含め原本が同じであることを要求する。
######################################################################################################################################################
def equivalent(first, second):
    return first == second or remove(first, FIELDS) == remove(second, FIELDS)


######################################################################################################################################################
# check_private 関数
# 回収先が所有者限定の通常ファイルであることを検査する。
######################################################################################################################################################
def check_private(path):
    if path.is_symlink() or not path.is_file() or path.stat().st_mode & 0o077 or hasattr(os, 'getuid') and path.stat().st_uid != os.getuid():
        raise SetupError('認証を回収する設定は所有者限定の通常ファイルにしてください')


######################################################################################################################################################
# remove 関数
# 指定したscalarだけを空文字または復帰値へ置き換え、ほかの記載を保つ。
######################################################################################################################################################
def remove(content, fields, replacements=None):
    if not set(fields) <= FIELDS:
        raise SetupError('除去してよい認証項目ではありません')
    if replacements is not None and (set(replacements) != set(fields) or any(not isinstance(v, str) for v in replacements.values())):
        raise SetupError('復帰する認証項目が一致しません')
    text = content.decode('utf-8')
    document = yaml.compose(text)
    if not isinstance(document, yaml.MappingNode):
        raise SetupError('認証を回収する設定の形式が正しくありません')
    edits = []
    seen = set()

    ##################################################################################################################################################
    # walk 関数
    # 辞書のキーをたどり、重複・alias・複合値の認証を拒否する。
    ##################################################################################################################################################
    def walk(node, prefix=''):
        if not isinstance(node, yaml.MappingNode):
            return
        keys = set()
        for key, value in node.value:
            if not isinstance(key, yaml.ScalarNode) or key.value in keys or key.value == '<<':
                raise SetupError('設定の重複キーやmerge keyは使えません')
            keys.add(key.value)
            name = prefix + key.value
            if name in fields:
                if not isinstance(value, yaml.ScalarNode) or id(value) in seen:
                    raise SetupError('構築用認証は独立した文字列にしてください')
                seen.add(id(value))
                if text[value.start_mark.index:value.start_mark.index + 1] == '&':
                    raise SetupError('構築用認証にaliasは使えません')
                edits.append((value.start_mark.index, value.end_mark.index, json.dumps(replacements[name] if replacements is not None else '')))
            elif isinstance(value, yaml.MappingNode):
                walk(value, name + '.')
    walk(document)
    before = yaml.safe_load(text)
    for start, end, replacement in sorted(edits, reverse=True):
        text = text[:start] + replacement + text[end:]
    after = yaml.safe_load(text)
    from security.credentials import leaves
    old, new = leaves(before), leaves(after)
    changed = {key for key in set(old) | set(new) if old.get(key) != new.get(key)}
    if not changed <= fields or any(new.get(key) != (replacements[key] if replacements is not None else '') for key in changed):
        raise SetupError('認証項目以外も変わるため、回収を停止しました')
    return text.encode('utf-8')


######################################################################################################################################################
# consume 関数
# 原本と控えの認証を回収・復帰し、実際の旧hashに対応する証跡だけを更新する。
######################################################################################################################################################
def consume(path, state, fields=FIELDS, replacements=None):
    paths = [Path(path)]
    baseline = state / 'current-settings.yml'
    if baseline.exists() and baseline != path:
        paths.append(baseline)
    rewrites = []
    hashes = {}
    for source in paths:
        check_private(source)
        before = source.read_bytes()
        after = remove(before, fields, replacements)
        hashes[hashlib.sha256(before).hexdigest()] = hashlib.sha256(after).hexdigest()
        rewrites.append((source, after))
    pending = state / 'transient-settings-pending.json'
    if pending.exists():
        previous = json.loads(pending.read_text())
        if set(previous) != {'hashes'}:
            raise SetupError('認証回収の中断記録を確認できません')
        import re
        allowed = set(hashes) | set(hashes.values())
        if any(not re.fullmatch('[0-9a-f]{64}', old) or new not in allowed for old, new in previous['hashes'].items()):
            raise SetupError('認証回収の記録が現在の原本と一致しません')
        hashes = dict(previous['hashes'], **hashes)
    private_write(pending, json.dumps({'hashes': hashes}))
    for source, after in rewrites:
        private_write(source, after)
    for name in PROOFS:
        proof = state / name
        if not proof.exists():
            continue
        if proof.is_symlink():
            raise SetupError('認証回収に使う証跡がsymlinkです')
        record = json.loads(proof.read_text())
        old = record.get('settings_sha256')
        if old in hashes:
            record['settings_sha256'] = hashes[old]
            private_write(proof, json.dumps(record))
    pending.unlink()
