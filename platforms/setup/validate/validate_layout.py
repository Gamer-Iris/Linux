######################################################################################################################################################
# ファイル   : validate_layout.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

from pathlib import Path
import io
import json
import re
import subprocess
import tokenize
import yaml


SETUP_FILES = {
    'setup.sh', 'proxmox.py', 'orchestrate.py', 'apps.py', 'operations.py',
    'ansible.cfg', 'site.yml', 'requirements.yml', 'inventory.sh', 'inventory.py',
}
FOUR_SPACES = {'.py', '.java', '.ps1', '.psm1', '.psd1', '.bat', '.cmd'}
TEXT = FOUR_SPACES | {
    '', '.yml', '.yaml', '.json', '.sh', '.bash', '.cfg', '.ini', '.j2', '.xml', '.md',
    '.js', '.cjs', '.gs', '.css', '.html', '.sql', '.txt', '.csv', '.toml', '.properties',
}


######################################################################################################################################################
# yaml_ranges 関数
# YAMLの引用による折り返しと、配布用の設定本文の行を調べる。
######################################################################################################################################################
def yaml_ranges(text):
    quoted = set()
    configuration = set()
    lines = text.splitlines()
    for token in yaml.scan(text):
        if not isinstance(token, yaml.tokens.ScalarToken):
            continue
        rows = range(token.start_mark.line + 1, token.end_mark.line + 1)
        if token.style == '"':
            quoted.update(rows)
        elif token.style == '|' and lines[token.start_mark.line].strip().startswith(('nginx.conf:', 'Corefile:')):
            configuration.update(rows)
    return quoted, configuration


######################################################################################################################################################
# indentation_errors 関数
# 埋め込みコードも含め、字下げの単位と続きの行の段差を確認する。
# @param  text               : 検査対象の本文
# @param  suffix             : ファイルの拡張子
# @return list               : 違反の行番号
######################################################################################################################################################
def indentation_errors(text, suffix):
    unit = 4 if suffix in FOUR_SPACES else 2
    errors = []
    previous = ''
    continuation = None
    quoted, configuration = set(), set()
    if suffix in ('.yml', '.yaml'):
        try:
            quoted, configuration = yaml_ranges(text)
        except yaml.MarkedYAMLError as error:
            errors.append(error.problem_mark.line + 1 if error.problem_mark else 1)
    javadoc = False
    for number, line in enumerate(text.splitlines(), 1):
        body = line.lstrip(' \t')
        indent = len(line) - len(body)
        if suffix == '.java' and body.startswith('/**'):
            javadoc = True
        margin = int(javadoc and body.startswith('*') and indent % unit == 1)
        if javadoc and '*/' in body:
            javadoc = False
        if '\t' in line[:indent] or (indent - margin) % unit:
            errors.append(number)
        if not body or margin:
            continue
        base = len(previous) - len(previous.lstrip())
        head = previous.strip()
        limit = base + unit
        if suffix in ('.yml', '.yaml', '.j2') and head.startswith('- '):
            limit += 2
        if suffix == '.md' and re.match(r'\d+\. ', head):
            limit += 2
        # 配布する設定本文はブロック内の4字を保つ。
        if number in configuration and head.endswith('{'):
            limit += 2
        if suffix == '.j2' and head.startswith('{%'):
            continue
        # 引用やヒアドキュメントの終端では呼出し元の段に戻る。
        resumed = suffix in ('.py', '.sh', '.bash') and (
            head.startswith(("'''", '"""', "' ", ')"')) or re.fullmatch(r'[A-Z_]+', head)
        )
        if continuation is not None:
            if indent != continuation:
                errors.append(number)
        elif indent > limit and not resumed:
            errors.append(number)
        if suffix in ('.py', '.sh', '.bash', '.yml', '.yaml') and number not in quoted and body.endswith('\\') and not body.startswith('#'):
            if continuation is None:
                continuation = indent + unit
        else:
            continuation = None
        previous = line
    return sorted(set(errors))


######################################################################################################################################################
# frame_errors 関数
# 元からある罫線・見出し・罫線の並びを、途中への挿入も含めて照合する。
# @param  text               : 現在のソース本文
# @param  frames             : 元の三行枠の一覧
# @return list               : 欠けた枠の題名
######################################################################################################################################################
def frame_errors(text, frames):
    return [frame[1] for frame in frames if '\n'.join(frame) not in text]


######################################################################################################################################################
# bracket_errors 関数
# 複数行の括弧内を一段深くそろえ、開始直後と閉じ括弧の改行も確認する。
# @param  text               : Pythonのソース
# @return list               : 違反の行番号
######################################################################################################################################################
def bracket_errors(text):
    lines = text.splitlines()
    stack, errors, seen = [], set(), set()
    ignored = {tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT, tokenize.ENDMARKER}
    for token in tokenize.generate_tokens(io.StringIO(text).readline):
        if token.type in ignored:
            continue
        row, column = token.start
        closing = token.type == tokenize.OP and token.string in ')]}'
        if row not in seen and stack:
            expected = stack[-1][1] + (0 if closing else 4)
            if column != expected:
                errors.add(row)
        seen.add(row)
        if token.type == tokenize.STRING:
            seen.update(range(row + 1, token.end[0] + 1))
        if token.type != tokenize.OP:
            continue
        if token.string in '([{':
            stack.append((token, len(lines[row - 1]) - len(lines[row - 1].lstrip())))
        elif closing:
            opening, indent = stack.pop()
            if opening.start[0] == row:
                continue
            tail = lines[opening.end[0] - 1][opening.end[1]:].strip()
            if tail and not tail.startswith('#'):
                errors.add(opening.start[0])
            if lines[row - 1][:column].strip() or column != indent:
                errors.add(row)
    return sorted(errors)


######################################################################################################################################################
# misplaced 関数
# setup直下の入口とAnsible用ファイル以外を検出する。
######################################################################################################################################################
def misplaced(name):
    path = Path(name)
    return path.parent == Path('platforms/setup') and path.name not in SETUP_FILES


######################################################################################################################################################
# main 関数
# 登録対象の全資材と既存枠を読み取り、字下げ・枠の違反を報告する。
# @return int                : 全合格は0、違反がある場合は1
######################################################################################################################################################
def main():
    root = Path(__file__).resolve().parents[3]
    frames = json.loads(Path(__file__).with_name('comment_frames.json').read_text(encoding='utf-8'))
    failures = 0
    for repository in (root, root.parent / 'Windows', root.parent / 'Minecraft'):
        if not (repository / '.git').exists():
            continue
        names = subprocess.check_output(['git', '--no-optional-locks', '-C', str(repository), 'ls-files', '-z', '--cached', '--others', '--exclude-standard']).decode().split('\0')
        for name in sorted(set(names) - {''}):
            if repository == root and misplaced(name):
                print('setup直下には置けません: ' + name)
                failures += 1
            path = repository / name
            suffix = path.suffix.lower()
            if suffix not in TEXT or path.is_symlink() or not path.is_file():
                continue
            if path.name in ('settings_secret.yml', 'settings_secret.yaml', 'settings_input.yml', 'fgo_main.py'):
                continue
            if path.name.endswith(('-OFL.txt', '-LICENSE.txt')) or 'diagrams' in Path(name).parts:
                continue
            text = path.read_text(encoding='utf-8-sig')
            errors = indentation_errors(text, suffix)
            if suffix == '.py':
                errors += bracket_errors(text)
            errors += frame_errors(text, frames.get(repository.name + '/' + name, []))
            for error in errors:
                print(repository.name + '/' + name + ': ' + str(error))
            failures += len(errors)
    print('Frame/indentation errors:', failures)
    return int(bool(failures))

if __name__ == '__main__':
    raise SystemExit(main())
