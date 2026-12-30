######################################################################################################################################################
# ファイル   : validate_workflow_shell.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Check workflow Bash bodies directly with the existing ShellCheck on Windows."""
from pathlib import Path
import json
import re
import shutil
import subprocess
import time
import yaml

root = Path(__file__).resolve().parents[3]
if not shutil.which('shellcheck'):
    raise SystemExit('ShellCheckが見つかりません。未実行です')
rows = []
for path in sorted((root / '.github/workflows').glob('*.yml')):
    workflow = yaml.safe_load(path.read_text(encoding='utf-8'))
    for job_name, job in workflow.get('jobs', {}).items():
        for index, step in enumerate(job.get('steps', [])):
            if not isinstance(step.get('run'), str):
                continue
            shell = step.get('shell', job.get('defaults', {}).get('run', {}).get('shell', workflow.get('defaults', {}).get('run', {}).get('shell', 'bash')))
            if shell not in ('bash', 'sh'):
                rows.append({'workflow': path.name, 'job': job_name, 'step': index, 'shell': shell, 'exit': None})
                continue
            # GitHubはシェルに渡す前に式を展開する。
            # 式の型とコンテキストはactionlintで別に検査する。
            code = re.sub(r'\$\{\{.*?\}\}', 'EXPRESSION', step['run'], flags=re.S)
            result = subprocess.run(
                [shutil.which('shellcheck'), '--shell=' + shell, '--severity=warning', '--format=json', '-'],
                input=code.encode(), capture_output=True, timeout=30
            )
            issues = json.loads(result.stdout or b'[]')
            rows.append({'workflow': path.name, 'job': job_name, 'step': index, 'shell': shell, 'exit': result.returncode, 'issues': issues})
            for issue in issues:
                print(path.name, job_name, 'step=' + str(index), 'line=' + str(issue['line']), 'SC' + str(issue['code']))
failed = any(row['exit'] not in (None, 0) for row in rows)
print('Bash/sh steps:', sum(row['exit'] is not None for row in rows), 'non-shell:', sum(row['exit'] is None for row in rows), 'exit=' + str(int(failed)))
raise SystemExit(int(failed))
