######################################################################################################################################################
# ファイル   : check_release.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""公開PRの前に既存の全検査を実行し、各終了コードと件数を記録する。"""
from pathlib import Path
import sys

# 直接実行でもsetupの共通部品を読み込めるよう、基点をそろえる。
sys.path.insert(0, str(next(parent for parent in Path(__file__).resolve().parents if (parent / 'setup.sh').is_file() and (parent / 'site.yml').is_file())))

import argparse
import json
import re
import subprocess
from concurrent.futures import ThreadPoolExecutor

ROOT = Path(__file__).resolve().parents[3]
HERE = Path(__file__).resolve().parent


######################################################################################################################################################
# checks 関数
# 本番の秘密設定を読まず、合成設定で形式検査を含む全検査を組み立てる。
######################################################################################################################################################
def checks():
    from validate.crosscutting.test_validate_settings import valid_settings
    result = [('test_all', [sys.executable, str(HERE / 'required_runtime_tests.py'), 'discover', '-s', str(HERE), '-t', str(HERE.parent), '-p', 'test_*.py'], None)]
    for path in sorted(HERE.glob('validate_*.py')):
        stdin = json.dumps(valid_settings()).encode() if path.name == 'validate_settings.py' else None
        result.append((path.name, [sys.executable, str(path)], stdin))
    for path in [HERE / 'check_secrets.sh', *sorted(HERE.glob('validate_*.sh'))]:
        result.append((path.name, ['bash', str(path)], None))
    scripts = sorted(str(path.relative_to(ROOT)) for path in (ROOT / 'platforms').rglob('*.sh'))
    result.extend(
        [
            ('actionlint', ['actionlint', '-shellcheck=', *map(str, (ROOT / '.github/workflows').glob('*.yml'))], None),
            ('shellcheck', ['shellcheck', '--severity=warning', '--shell=bash', *scripts], None),
            ('bash-syntax', ['bash', '-c', 'for file in "$@"; do bash -n "$file" || exit; done', 'check', *scripts], None),
            ('yamllint', ['yamllint', '-c', '.config/yamllint.yml', 'platforms/kubernetes', 'platforms/setup', 'platforms/settings', '.github/workflows'], None)
        ]
    )
    return result


######################################################################################################################################################
# execute 関数
# 終了コードを加工せず保存し、件数を出さない検査は件数なしと区別する。
######################################################################################################################################################
def execute(item):
    name, arguments, stdin = item
    try:
        result = subprocess.run(arguments, input=stdin, cwd=ROOT, capture_output=True, timeout=1200)
        output = (result.stdout + result.stderr).decode('utf-8', errors='replace')
        code = result.returncode
    except subprocess.TimeoutExpired:
        output, code = 'TIMEOUT', 124
    except OSError:
        output, code = 'MISSING EXECUTABLE', 127
    counts = re.findall(r'Ran (\d+) tests?', output)
    skipped = re.findall(r'skipped=(\d+)', output)
    if name == 'test_all' or (code and name in ('validate_all.sh', 'validate_python.sh')):
        # 静的検査の出力は含めず、共通の試験報告だけを表示する。
        from validate.required_runtime_tests import HEADING
        start = output.find(HEADING)
        if start >= 0:
            print(output[start:].rstrip(), flush=True)
    print(name + ' exit=' + str(code), flush=True)
    return {'check': name, 'exit': code, 'tests': int(counts[-1]) if counts else None, 'skipped': int(skipped[-1]) if skipped else 0, 'output': output}


######################################################################################################################################################
# main 関数
# 同じ試験を内包する3検査は順に、独立した静的検査は並行して実行する。
######################################################################################################################################################
def main():
    parser = argparse.ArgumentParser()
    parser.add_argument('--output', type=Path, required=True)
    args = parser.parse_args()
    entries = checks()
    runtime = {'test_all', 'validate_all.sh', 'validate_python.sh'}
    results = []
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures = [pool.submit(execute, item) for item in entries if item[0] not in runtime]
        for item in entries:
            if item[0] in runtime:
                results.append(execute(item))
        results.extend(future.result() for future in futures)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding='utf-8')
    return int(any(item['exit'] for item in results))


if __name__ == '__main__':
    raise SystemExit(main())
