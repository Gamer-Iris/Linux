######################################################################################################################################################
# ファイル   : version_catalog.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""公開資材の固定値を版台帳へ結び付け、写しのずれを検出する。"""
from pathlib import Path
import sys
import hashlib
import argparse
import json
import re
import subprocess

# 直接実行でもsetupの共通部品を読み込めるよう、基点をそろえる。
sys.path.insert(0, str(next(parent for parent in Path(__file__).resolve().parents if (parent / 'setup.sh').is_file() and (parent / 'site.yml').is_file())))

from security.ssh_keys import SetupError

ROOT = Path(__file__).resolve().parents[3]





LOCK = 'platforms/settings/versions.lock.json'
PIN = re.compile(r'(?<![\w.])(?:sha256:)?[a-f0-9]{64}(?!\w)|(?<![\w.])v?\d+\.\d+(?:\.build\.\d+-stable|\.\d+)?(?:[-+][A-Za-z0-9_.~-]+)?(?![\w.])|(?<=@)[a-f0-9]{40}(?!\w)')
EXCLUDED_PARTS = {'.git', '__pycache__', 'target', 'node_modules', 'logs', '.tmp-actionlint', 'diagrams', 'validate'}
EXCLUDED_FILES = {'settings_secret.yml', 'versions_rollback.yml', 'versions.lock.json', 'version_catalog.py', 'minecraft-jar-lock.yml'}
GENERATED = {'platforms/kubernetes/apps/minecraft/settings/minecraft-jars.lock.json': 'minecraft', 'platforms/kubernetes/apps/rook-ceph/rook-scripts.lock.json': 'rook_scripts'}
SUFFIXES = {'.yml', '.yaml', '.json', '.xml', '.py', '.sh', '.md', '.txt'}


######################################################################################################################################################
# files 関数
# 秘密原本、生成物、試験の架空版を開かず、公開資材だけを列挙する。
######################################################################################################################################################
def files(root):
    result = subprocess.run(
        ['git', '-c', 'safe.directory=' + root.as_posix(), 'ls-files', '-z', '--cached', '--others', '--exclude-standard'],
        cwd=root, capture_output=True, check=True, timeout=30
    )
    for name in sorted(set(result.stdout.decode('utf-8').split('\0')) - {''}):
        relative = Path(name)
        path = root / relative
        if relative.is_absolute() or '..' in relative.parts or path.is_symlink():
            raise SetupError('公開資材の一覧に範囲外のパスがあります')
        if any(part.startswith('.validation-') for part in relative.parts):
            continue
        if path.is_file() and not EXCLUDED_PARTS.intersection(relative.parts) and path.name not in EXCLUDED_FILES and name not in GENERATED and path.suffix in SUFFIXES:
            yield path


######################################################################################################################################################
# inventory 関数
# 固定版・digest・Actionsのcommitを、ファイルと出現順に対応付ける。
######################################################################################################################################################
def inventory(root):
    path = root / LOCK
    catalog = json.loads(path.read_text(encoding='utf-8')).get('catalog', {}) if path.exists() else {}
    structured = catalog.get('structured', [])
    result = {}
    for path in files(root):
        relative = path.relative_to(root).as_posix()
        if relative in catalog.get('file_locks', {}):
            continue
        masked = mask_structured(path.read_text(encoding='utf-8'), relative, structured)
        if re.search(r'''java-version:\s*["']?\d+|<(?:maven.compiler.source|maven.compiler.target|release)>\d+</''', masked):
            raise SetupError('整数で指定した版の担当がありません: ' + relative)
        tokens = [match.group() for match in PIN.finditer(masked)]
        if tokens:
            result[path.relative_to(root).as_posix()] = tokens
    return result


######################################################################################################################################################
# mask_structured 関数
# 全体を別に照合するURLなどを数え直さず、その他の新しい版は検出対象に残す。
######################################################################################################################################################
def mask_structured(text, relative, structured):
    result = text
    for row in structured:
        if row['path'] == relative:
            for match in re.finditer(row['pattern'], text):
                result = result[:match.start(1)] + ' ' * len(match[1]) + result[match.end(1):]
    return result


######################################################################################################################################################
# resolve 関数
# 台帳内の項目パスだけをたどり、任意コードやファイル参照を受け付けない。
######################################################################################################################################################
def resolve(lock, pointer):
    value = lock
    for key in pointer:
        value = value[int(key)] if isinstance(value, list) else value[key]
    if not isinstance(value, (str, int)) or isinstance(value, bool):
        raise SetupError('版の参照先は単一の値にしてください')
    return str(value)


######################################################################################################################################################
# rendered 関数
# 台帳の単一値へ、写しに必要なv接頭辞などの書式だけを加える。
######################################################################################################################################################
def rendered(lock, row):
    return row.get('format', '{value}').format(value=resolve(lock, row['pointer']))


######################################################################################################################################################
# synchronize 関数
# 全出力を照合してから固定値だけを置き換え、改行と周辺の処理を保つ。
# @note   新しい固定値に更新担当がなければ、書込み前に拒否する。
######################################################################################################################################################
def synchronize(root=ROOT, *, write=False, repair=False):
    path = root / LOCK
    lock = json.loads(path.read_text(encoding='utf-8'))
    if path.stat().st_size >= 900000:
        raise SetupError('版台帳がContents APIの安全上限に近づいています')
    catalog = lock['catalog']
    for name, entry in catalog.get('file_locks', {}).items():
        if name not in ('platforms/setup/confirmation/game/clients/package-lock.json', 'platforms/setup/confirmation/game/confirmation-game-lock.json'):
            raise SetupError('依存lockの対象が違います')
        file = root / name
        if file.is_symlink() or entry.get('owner') != 'confirmation-clients' or hashlib.sha256(file.read_bytes()).hexdigest() != entry.get('sha256'):
            raise SetupError('依存lockが承認した内容と違います')
    observed = inventory(root)
    bindings = catalog['bindings']
    if set(observed) != set(bindings):
        raise SetupError('版の一覧に未登録または削除されたファイルがあります')
    pending = {}
    from game.minecraft.minecraft_release import jar_config
    import yaml
    jar_path = root / 'platforms/kubernetes/apps/minecraft/minecraft-jar-lock.yml'
    if jar_path.is_symlink():
        raise SetupError('本体jarの生成先がリンクです')
    jar_text = jar_path.read_text(encoding='utf-8')
    if yaml.safe_load(jar_text) != jar_config(lock['minecraft']):
        header = jar_text[:jar_text.index('apiVersion:')]
        pending[jar_path] = (header + yaml.safe_dump(jar_config(lock['minecraft']), sort_keys=False, allow_unicode=True)).encode()
    for relative, key in GENERATED.items():
        target = root / relative
        if target.is_symlink():
            raise SetupError('版の生成先がリンクです')
        content = json.dumps(lock[key], ensure_ascii=False, indent=2) + '\n'
        if json.loads(target.read_text(encoding='utf-8')) != lock[key]:
            pending[target] = content.encode('utf-8')
    for relative, rows in bindings.items():
        if len(observed[relative]) != len(rows) or (observed[relative] != [row['materialized'] for row in rows] and not (write and repair)):
            raise SetupError('版の写しに台帳と異なる値があります: ' + relative)
        values = []
        for row in rows:
            owner = row['owner']
            if owner not in catalog['owners'] or not catalog['owners'][owner].get('method'):
                raise SetupError('更新担当のない固定値があります: ' + relative)
            if catalog['owners'][owner]['method'] == 'fixed' and not catalog['owners'][owner].get('reason'):
                raise SetupError('固定する例外の理由がありません')
            values.append(rendered(lock, row))
        raw = (root / relative).read_bytes()
        text = raw.decode('utf-8')
        matches = list(PIN.finditer(mask_structured(text, relative, catalog.get('structured', []))))
        for match, replacement in reversed(list(zip(matches, values))):
            text = text[:match.start()] + replacement + text[match.end():]
        if text.encode('utf-8') != raw:
            pending[root / relative] = text.encode('utf-8')
        if write:
            for row, value in zip(rows, values):
                row['materialized'] = value
    for row in catalog.get('structured', []):
        relative = row['path']
        if relative not in {path.relative_to(root).as_posix() for path in files(root)}:
            raise SetupError('構造付き版の参照先が公開資材ではありません')
        if row['owner'] not in catalog['owners']:
            raise SetupError('構造付き版の担当がありません')
        target = root / relative
        text = pending.get(target, target.read_bytes()).decode('utf-8')
        matches = list(re.finditer(row['pattern'], text))
        if not matches or [match[1] for match in matches] != row['materialized']:
            raise SetupError('構造付き版の写しが台帳と違います: ' + relative)
        replacement = rendered(lock, row)
        for match in reversed(matches):
            text = text[:match.start(1)] + replacement + text[match.end(1):]
        if text.encode('utf-8') != target.read_bytes():
            pending[target] = text.encode('utf-8')
        if write:
            row['materialized'] = [replacement] * len(matches)
    if pending and not write:
        raise SetupError('版の写しが古いままです。version_catalog.py syncを実行してください')
    if write:
        for target, content in pending.items():
            target.write_bytes(content)
        path.write_text(json.dumps(lock, ensure_ascii=False, indent=2) + '\n', encoding='utf-8', newline='\n')
    return len(pending)


######################################################################################################################################################
# main 関数
# 同期、ずれの検査、担当一覧の表示を同じ台帳から行う。
######################################################################################################################################################
def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('action', choices=('check', 'sync', 'list'))
    args = parser.parse_args()
    if args.action == 'list':
        catalog = json.loads((ROOT / 'platforms/settings/versions.lock.json').read_text(encoding='utf-8'))['catalog']
        for name, owner in sorted(catalog['owners'].items()):
            print(name + '\t' + owner['method'] + '\t' + owner.get('source', ''))
    else:
        count = synchronize(write=args.action == 'sync')
        print('version catalog: ' + str(count) + ' files')


if __name__ == '__main__':
    try:
        main()
    except (SetupError, KeyError, ValueError, OSError):
        raise SystemExit('版台帳と公開資材の照合が失敗しました')
