######################################################################################################################################################
# ファイル   : confirmation_records.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import hashlib
from functools import lru_cache
import hmac
import json
import os
import re
import secrets
import stat
import time
from pathlib import Path

from core.automation_runtime import private_write

TTL = 86400
HOSTS = ('ubuntu-101', 'ubuntu-201', 'ubuntu-301')
WORKERS = HOSTS[1:]


######################################################################################################################################################
# digest 関数
# 設定や秘密の値を残さず、型も区別して照合する。
######################################################################################################################################################
def digest(value):
    return hashlib.sha256(encoded(value)).hexdigest()


######################################################################################################################################################
# encoded 関数
# 署名と照合で同じ表現を使用し、不定値を拒否する。
######################################################################################################################################################
def encoded(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()


######################################################################################################################################################
# secure 関数
# 親フォルダと通常ファイルの所有・リンク・権限を検査する。
######################################################################################################################################################
def secure(path, folder=False):
    info = path.lstat()
    valid = stat.S_ISDIR(info.st_mode) if folder else stat.S_ISREG(info.st_mode) and info.st_nlink == 1
    if not valid or path.resolve() != path.absolute():
        raise ValueError('記録の参照先が不正です')
    if os.name == 'posix' and (info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != (0o700 if folder else 0o600)):
        raise ValueError('記録の所有者または権限が不正です')


######################################################################################################################################################
# storage 関数
# 作業の排他中だけ保護鍵を初期化し、読取り時に再作成しない。
######################################################################################################################################################
def storage(state, create=False):
    folder = state / 'confirmation-evidence'
    if create:
        folder.mkdir(mode=0o700, exist_ok=True)
    secure(folder, True)
    key = folder / 'integrity.key'
    if create and not key.exists():
        with os.fdopen(os.open(key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), 'wb') as stream:
            stream.write(secrets.token_bytes(32))
    secure(key)
    secret = key.read_bytes()
    if len(secret) != 32:
        raise ValueError('記録の検証鍵が不正です')
    return folder, secret


######################################################################################################################################################
# save 関数
# 保存するファイル名も認証対象にし、別の項目との入替えを防ぐ。
######################################################################################################################################################
def save(folder, secret, name, row):
    tag = hmac.digest(secret, encoded([name, row]), 'sha256').hex()
    private_write(folder / name, encoded({'row': row, 'tag': tag}))
    secure(folder / name)


######################################################################################################################################################
# load 関数
# 内容が認証できた記録だけを受け取る。
######################################################################################################################################################
def load(folder, secret, name):
    path = folder / name
    secure(path)
    raw = path.read_bytes()
    data = json.loads(raw)
    if set(data) != {'row', 'tag'} or raw != encoded(data):
        raise ValueError('記録の形式が不正です')
    tag = hmac.digest(secret, encoded([name, data['row']]), 'sha256').hex()
    if not hmac.compare_digest(tag, data['tag']):
        raise ValueError('記録の改変を検出しました')
    return data['row']


######################################################################################################################################################
# phases 関数
# 項目の正本から実施時期を読み、現在の構成・クラスタに限定する。
######################################################################################################################################################
@lru_cache(maxsize=1)
def phases(body):
    import yaml
    return {row['id']: row['phase'] for row in yaml.safe_load(body)['items']}


######################################################################################################################################################
# identity 関数
# 現在の環境と項目書を作業記録に結び付ける。
######################################################################################################################################################
def identity(settings, state, number):
    from confirmation.run.confirmation_suite import CATALOG
    from confirmation.run.confirmation_criteria import TARGETS
    body = CATALOG.read_bytes()
    phase = phases(body)[number]
    uid = (state / 'cluster-uid').read_text().strip() if number not in EARLY else 'before-init'
    if not uid:
        raise ValueError('環境識別子がありません')
    return dict(schema=2, source='operation', item=number, phase=phase, target=TARGETS[number], cluster=uid, settings=digest(settings), catalog=hashlib.sha256(body).hexdigest())


EARLY = ('K07-01', 'H07-01', 'H08-01')


######################################################################################################################################################
# begin 関数
# 各処理の開始時点で前回の有効な結果を失効させる。
######################################################################################################################################################
def begin(settings, state, number, run, generation):
    if not all(isinstance(token, str) and re.fullmatch('[a-zA-Z0-9._-]{1,128}', token) for token in (run, generation)):
        raise ValueError('処理と世代の識別子が必要です')
    anchor = dict(identity(settings, state, number), run=run, generation=generation, nonce=secrets.token_hex(16), started=time.time())
    folder, secret = storage(state, True)
    save(folder, secret, number + '.current', anchor)
    return anchor


######################################################################################################################################################
# finish 関数
# 完了時の実測を開始記録に結び、再開前の遅延書込みを拒否する。
######################################################################################################################################################
def finish(settings, state, anchor, facts):
    number = anchor['item']
    folder, secret = storage(state)
    current = load(folder, secret, number + '.current')
    if encoded(current) != encoded(anchor) or any(anchor[k] != v for k, v in identity(settings, state, number).items()):
        raise ValueError('対象の作業または世代が変わりました')
    if not measured(facts, anchor):
        raise ValueError('実測値だけを記録できます')
    save(folder, secret, number + '.json', dict(anchor=anchor, observed=time.time(), facts=facts))


######################################################################################################################################################
# read 関数
# 開始・完了・今回の設定と有効時間をそれぞれ照合してから対象別に判定する。
######################################################################################################################################################
def read(settings, state, number, expected=None):
    from confirmation.run.confirmation_criteria import evaluate
    try:
        folder, secret = storage(state)
        anchor = load(folder, secret, number + '.current')
        proof = load(folder, secret, number + '.json')
        now = time.time()
        if expected is not None and encoded(expected) != encoded(anchor):
            return None
        if set(proof) != {'anchor', 'observed', 'facts'} or not all(isinstance(anchor[k], str) and re.fullmatch('[a-zA-Z0-9._-]{1,128}', anchor[k]) for k in ('run', 'generation', 'nonce')):
            return None
        if encoded(anchor) != encoded(proof['anchor']) or not now - TTL <= anchor['started'] <= proof['observed'] <= now:
            return None
        if any(encoded(anchor[k]) != encoded(v) for k, v in identity(settings, state, number).items()):
            return None
        facts = proof['facts']
        if not measured(facts, anchor):
            return None
        if 'measured_at' in facts and not now - TTL <= facts['measured_at'] <= anchor['started']:
            return None
        if number.startswith('R04') and (facts['new_uid'] != anchor['cluster'] or facts['source'] != anchor['generation']):
            return False
        if number == 'R09-02' and facts.get('reconnect_at'):
            full = state / 'latest-full-backup'
            restored = state / 'restore-verified.json'
            if full.is_file() and not full.is_symlink() and restored.is_file() and not restored.is_symlink():
                if facts['reconnect_at'] <= full.stat().st_mtime <= restored.stat().st_mtime <= now:
                    current = json.loads(restored.read_bytes())
                    if current['run'] == full.read_text().strip() and current['checked']['cluster_uid'] == anchor['cluster']:
                        facts['backup'] = True
                        facts['data'] = bool(current['checked'].get('databases') and current['checked'].get('volumes'))
        if number == 'B09-01' and facts.get('backup_run'):
            if set(facts['read_claims']) != set(facts['claims']) or facts.get('overwritten'):
                return False
        if number == 'R09-03':
            if facts.get('ordinary_closures') != 2:
                return False if facts.get('ordinary_closures') is not None else None
            if not facts.get('requested'):
                return None
            closure = load(folder, secret, 'publication.json')
            second = closure['second']
            if anchor['run'] != second['run'] or not facts['requested'] <= facts['game_end'] <= facts['tunnel_end'] <= proof['observed'] <= closure['stopped'] <= closure['closed'] <= now:
                return None
            if closure['first']['run'] == second['run'] or not closure['deadline'] <= second['deadline'] <= closure['first']['deadline']:
                return False
            checks = [closure[phase].get(key) for phase in ('initial', 'final') for key in ('W09-02', 'W09-03')]
            music = settings.get('features', {}).get('smb', True)
            checks.extend(closure['final'].get('W07-0' + str(i)) for i in range(1, 4 if music is False else 5))
            if 'NG' in checks:
                return False
            facts.update(on_time=closure['closed'] < closure['deadline'], guards=closure.get('guards'), tunnel=closure.get('tunnel'), external=True if set(checks) == {'OK'} else None)
        return evaluate(number, facts, settings)
    except (ImportError, OSError, ValueError, KeyError, TypeError, IndexError, AttributeError, ArithmeticError):
        return None


######################################################################################################################################################
# measured 関数
# 模擬入力や結論だけを渡した記録は使わない。
######################################################################################################################################################
def measured(facts, anchor=None):
    if not isinstance(facts, dict) or not facts:
        return False
    if anchor and (set(facts).intersection(set(anchor) - {'source'}) or ('source' in facts and not anchor['item'].startswith('R04'))):
        return False
    pending = [facts]
    while pending:
        row = pending.pop()
        if isinstance(row, dict):
            if set(row).intersection(('mock', 'simulation', 'simulated', 'fixture', 'status', 'result', 'synthetic')):
                return False
            if row.get('source') in ('mock', 'simulation', 'fixture', 'synthetic', 'scenario'):
                return False
            pending.extend(row.values())
        elif isinstance(row, list):
            pending.extend(row)
    return True
