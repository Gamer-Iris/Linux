#!/usr/bin/env python3
######################################################################################################################################################
# ファイル   : validate_comments.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import ast
import html
import io
import json
from pathlib import Path
import re
import subprocess
import tokenize

ROOT = Path(__file__).resolve().parents[3]
BORDER = re.compile(r"\s*#{20,}\s*$")
SHELL_FUNCTION = re.compile(r"\s*(?:function\s+([A-Za-z_][\w-]*)\s*(?:\(\s*\))?|([A-Za-z_][\w-]*)\s*\(\s*\))\s*(?:\{|$)")
HEREDOC = re.compile(r"<<(-?)\s*(?:'([^'\n]+)'|\"([^\"\n]+)\"|([A-Za-z_][A-Za-z_0-9]*))")


LIMIT = 60
GUIDES = ('README.md', 'docs/setup.md', 'docs/minecraft.md', 'docs/operations.md')


######################################################################################################################################################
# visible 関数
# Markdownの表示部分だけを残し、コード内の記号は文字として扱う。
######################################################################################################################################################
def visible(text):
    text = re.sub(r'!?\[([^\]]*)\]\((?:[^()]|\([^()]*\))*\)', r'\1', text)
    parts = re.split(r'(\x60+[^\x60]*\x60+)', text)
    for i, value in enumerate(parts):
        if i % 2:
            parts[i] = value.strip(chr(96))
            continue
        value = re.sub(r'(?<!\w)([*_]{1,2})(\S(?:.*?\S)?)\1(?!\w)', r'\2', value)
        value = re.sub(r'<(?:/?[a-zA-Z][^>]*|!--.*?--)>', '', value)
        value = re.sub(r'\*\*|~~|(?<!\w)__(?!\s)|(?<!\s)__(?!\w)', '', value)
        parts[i] = html.unescape(value.replace(r'\|', '|'))
    return ''.join(parts).strip()


######################################################################################################################################################
# cells 関数
# 各行を表の欄と表示上の改行で区切り、原文の位置を保つ。
######################################################################################################################################################
def cells(text):
    fence = None
    header = False
    for n, line in enumerate(text.splitlines(), 1):
        match = re.match(r'^\s*(?:>\s*)?(\x60{3,}|~{3,})', line)
        if match:
            if not fence:
                fence = match[1]
            elif match[1].startswith(fence):
                fence = None
            continue
        if fence:
            continue
        if line.lstrip().startswith('<!--'):
            header = True
        if header:
            header = '-->' not in line
            continue
        table = line.strip().startswith('|')
        if not line.strip() or re.fullmatch(r'[\s|:\-]+', line):
            continue
        if table:
            raw = re.split(r'(?<!\\)\|', line.strip().removeprefix('|').removesuffix('|'))
        else:
            raw = [re.sub(r'^\s*(?:>\s*)?(?:#{1,6}\s+|[-+*]\s+|\d+\.\s+)?', '', line)]
        for index, cell in enumerate(raw):
            pieces = re.split(r'(\x60+[^\x60]*\x60+)', cell)
            for pos in range(0, len(pieces), 2):
                pieces[pos] = re.sub(r'<br\s*/?>', '\n', pieces[pos], flags=re.I)
            for part in ''.join(pieces).split('\n'):
                yield n, index, part.strip(), visible(part)


######################################################################################################################################################
# too_long 関数
# 表示文字で共通の長さを判定する。
######################################################################################################################################################
def too_long(value):
    # URLは途中で区切ると参照できないため、単独のものだけを除く。
    return len(value) > LIMIT and not re.fullmatch(r'https?://\S+', value)


######################################################################################################################################################
# prose_lines 関数
# 値、指示コメントと固定ヘッダーを除き、説明の行番号と本文を返す。
######################################################################################################################################################
def prose_lines(text, suffix):
    lines = text.splitlines()
    excluded = set()
    inline = {}
    if suffix == '.py':
        numbers = set()
        for tok in tokenize.generate_tokens(io.StringIO(text).readline):
            if tok.type == tokenize.COMMENT:
                numbers.add(tok.start[0])
                if tok.line[:tok.start[1]].strip():
                    inline[tok.start[0]] = tok.string
    elif suffix == '.sh':
        numbers = shell_outline(text, inline)[0] | set(inline)
    else:
        if suffix in ('.yml', '.yaml'):
            import yaml
            for tok in yaml.scan(text, Loader=getattr(yaml, 'CSafeLoader', yaml.SafeLoader)):
                if isinstance(tok, yaml.tokens.ScalarToken) and tok.end_mark.line > tok.start_mark.line:
                    excluded.update(range(tok.start_mark.line + 2, tok.end_mark.line + 1 + bool(tok.end_mark.column)))
                if isinstance(tok, yaml.tokens.ScalarToken):
                    last = tok.end_mark.line
                    if last < len(lines) and tok.end_mark.column:
                        rest = lines[last][tok.end_mark.column:]
                        if re.match(r'\s+#', rest):
                            inline[last + 1] = rest.lstrip()
        numbers = set(range(1, len(lines) + 1)) - excluded
    history = next((i for i, line in enumerate(lines[:50]) if '【修正履歴】' in line), None)
    start = next((i for i in range(history or 0, len(lines)) if '#######' in lines[i]), -1) if history is not None else -1
    for i in sorted(numbers):
        line = inline.get(i, lines[i - 1]).strip()
        if i <= start + 1:
            continue
        if suffix in ('.java', '.gs', '.cjs', '.js') and not line.startswith(('/', '*')):
            trailing = re.match(r"""^[^"'/]+\s+(// .*)""", line)
            if trailing:
                line = trailing[1]
        if suffix == '.css' and not line.startswith(('/*', '*/')) and '{' in line:
            continue
        if suffix in ('.js', '.cjs', '.gs', '.css', '.java'):
            match = re.fullmatch(r'(?://|\*|/\*\*?)\s+(.*?)(?:\s*\*/)?', line)
        elif suffix == '.html':
            match = re.fullmatch(r'<!--\s*(.*?)\s*-->', line)
        else:
            match = re.fullmatch(r'--\s+(.*)' if suffix == '.sql' else r'#(?![#!])\s*(.*)', line)
        if not match:
            continue
        body = match[1].strip()
        if not body or body.startswith(('shellcheck ', 'yamllint ', 'noqa', 'type:', 'pragma:', 'self.')):
            continue
        if re.fullmatch(r'[\w-]+(?: 関数|クラス|メソッド)|[-=*_# ]+', body):
            continue
        yield i, body


######################################################################################################################################################
# version_pattern 関数
# 採用版の数字を抽出し、設定の係数や座標、規格値を除く。
######################################################################################################################################################
def version_pattern(lock):
    values = [*lock['versions'].values(), *lock['kubernetes'].values(), *lock['runtime_binaries'].values()]
    values.extend(item.get('version') for item in lock['minecraft'].values())
    values.extend(
        value for name, value in lock['extra'].items()
        if not name.startswith(('fixed-cvss-', 'fixed-0.', 'homepage-fixed-', 'oci-layout-'))
    )
    numbers = set()
    for value in values:
        match = re.fullmatch(r'v?(\d+(?:\.\d+)+)(?:[-+].*)?', str(value))
        if match and len(match[1]) >= 4:
            numbers.add(re.escape(match[1]))
    patterns = [r'(?<![\d.])(?:' + '|'.join(sorted(numbers)) + r')(?!\d|\.\d)'] if numbers else []
    for name, item in lock['minecraft'].items():
        if 'build' in item:
            prefix = r'(?:build\s*#?|ビルド|' + re.escape(name) + r'\s+b?)'
            patterns.append(prefix + r'\s*' + re.escape(str(item['build'])) + r'(?!\d)')
    return re.compile('|'.join(patterns) or r'(?!)', re.I)


######################################################################################################################################################
# manual_errors 関数
# 説明の連続行と、コード例を含む手順書の版の転記を調べる。
######################################################################################################################################################
def manual_errors(text, versions):
    errors = []
    count = 0
    lines = text.splitlines()
    for number, line in enumerate(lines, 1):
        # 物理機のOSと通信・評価の規格は利用者が選ぶ条件として記載できる。
        line = re.sub(r'(?:Proxmox VE \d+系|Ubuntu 26\.04|SMB 3\.1\.1|CVSS 3\.1|SIL OFL 1\.1)(?![\d.])', '', line)
        match = versions.search(line)
        if match:
            errors.append((number, '版台帳を参照してください ' + match[0]))
    prose = {
        number for number, _, part, _ in cells(text)
        if part and not re.match(r'(?:\s|#|\||[-+*] |\d+[.)] |<a[ >]|!\[|<img|---)', lines[number - 1])
    }
    for number in range(1, len(lines) + 2):
        if number in prose:
            count += 1
            continue
        if count > 2:
            errors.append((number - count, f'説明が{count}行連続'))
        count = 0
    return errors


######################################################################################################################################################
# guide_errors 関数
# 単独でコピーする長いコマンドを除き、欄ごとの超過を報告する。
######################################################################################################################################################
def guide_errors(text):
    return [
        (n, f'{index + 1}欄目の表示が{len(value)}字')
        for n, index, part, value in cells(text)
        if too_long(value) and not re.fullmatch(r'\x60(?:\./setup\.sh |python3 |kubectl )[^\x60]+\x60', part)
    ]


######################################################################################################################################################
# prose_errors 関数
# 説明の行数、長さ、用語と文末を検査し、注釈は本文と区別する。
######################################################################################################################################################
def prose_errors(text, suffix):
    errors = []
    previous, size = -1, 0
    lines = text.splitlines()
    for line, body in prose_lines(text, suffix):
        if too_long(body):
            errors.append((line, f'コメントが{len(body)}字'))
        if re.search(r'ディレクトリ|フォルダー|サーバ(?!ー)|ユーザ(?!ー)|(?:です|ます)。?$', body):
            errors.append((line, '用語または文末の不一致'))
        if body.startswith('@'):
            continue
        if re.search(r'(?:する|しない|できる|使う|返す|認める|許可する)$', body):
            errors.append((line, '文末の句点がない'))
        if not lines[line - 1].lstrip().startswith(('#', '//', '/*', '*', '<!--', '--')):
            continue
        size = size + 1 if previous + 1 == line else 1
        if size > 2:
            errors.append((line, '説明が2行を超える'))
        previous = line
    return errors


######################################################################################################################################################
# explanation 関数
# 定義の直前で枠の幅、見出し、説明と空行を照合する。
# @param  lines              : 全行
# @param  anchor             : 定義直前の行位置
# @param  comments           : 本物のコメント行番号
# @param  title              : 定義名と種別
# @param  indent             : 定義の字下げ幅
# @param  shell              : shellの指示コメントを考慮するか
# @return True               : 説明あり、False : 説明なし
######################################################################################################################################################
def explanation(lines, anchor, comments, title, indent, shell=False):
    border = ' ' * indent + '#' * (150 - indent)
    prefix = ' ' * indent + '# '
    end = anchor - 1
    if shell and end >= 0 and lines[end].startswith(prefix + 'shellcheck '):
        end -= 1
    if end < 3 or lines[end] != border or end + 1 not in comments:
        return False
    start = end - 1
    while start >= 0 and lines[start] != border:
        if start + 1 not in comments or not lines[start].startswith(prefix):
            return False
        start -= 1
    if start < 0 or start + 1 not in comments or end - start < 3 or lines[start + 1] != prefix + title:
        return False
    description = lines[start + 2][len(prefix):]
    if not re.fullmatch(r'[^@#\s。].*。', description) or re.search(r'ディレクトリ|フォルダー|サーバ(?!ー)|ユーザ(?!ー)|(?:です|ます)。$', description):
        return False
    first_note = start + 3
    if first_note < end and not lines[first_note].startswith((prefix + '@', prefix + ' ')):
        second = lines[first_note][len(prefix):]
        if not second.endswith('。') or too_long(second):
            return False
        first_note += 1
    if too_long(description) or any(not line.startswith((prefix + '@', prefix + ' ')) for line in lines[first_note:end]):
        return False
    previous = start
    while previous and not lines[previous - 1].strip():
        previous -= 1
    if previous and lines[previous - 1] == border and previous >= 3 and lines[previous - 3] == prefix + title:
        return False
    gap = 0 if not previous or (shell or indent) and lines[previous - 1].rstrip().endswith('{' if shell else ':') else 1 if shell or indent else 2
    return start - previous == gap


######################################################################################################################################################
# python_errors 関数
# デコレーターより前の枠を、定義名、種別、字下げと照合する。
# @param  text               : Pythonのソース
# @return 値                  : 不一致の行番号と名前の一覧
######################################################################################################################################################
def python_errors(text):
    tree = ast.parse(text)
    lines = text.splitlines()
    comments = {
        token.start[0] for token in tokenize.generate_tokens(io.StringIO(text).readline)
        if token.type == tokenize.COMMENT and not lines[token.start[0] - 1][:token.start[1]].strip()
    }
    errors = []
    parents = {child: parent for parent in ast.walk(tree) for child in ast.iter_child_nodes(parent)}
    types = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)
    for node in ast.walk(tree):
        if not isinstance(node, types):
            continue
        parent = parents[node]
        while not isinstance(parent, (*types, ast.Module)):
            parent = parents[parent]
        suffix = 'クラス' if isinstance(node, ast.ClassDef) else 'メソッド' if isinstance(parent, ast.ClassDef) else ' 関数'
        anchor = min([node.lineno, *(item.lineno for item in node.decorator_list)]) - 1
        doc = ast.get_docstring(node, clean=False)
        if doc is not None or not explanation(lines, anchor, comments, node.name + suffix, node.col_offset):
            errors.append((node.lineno, node.name))
    return sorted(errors)


######################################################################################################################################################
# shell_outline 関数
# 引用文字列とheredoc内を定義・説明として扱わず、shell本文の行だけを取り出す。
# @param  text               : shellのソース
# @param  inline             : 行末コメントを行番号ごとに記録する辞書
# @return 値                  : コメント行番号の集合と、関数定義を検索できる行の辞書
######################################################################################################################################################
def shell_outline(text, inline=None):
    comments, code, pending = set(), {}, []
    quote = None
    for number, line in enumerate(text.splitlines(), 1):
        if pending:
            delimiter, strip_tabs = pending[0]
            if (line.lstrip('\t') if strip_tabs else line) == delimiter:
                pending.pop(0)
            continue
        if quote is None and line.lstrip().startswith('#'):
            comments.add(number)
            continue
        if quote is None:
            code[number] = line
        index = 0
        while index < len(line):
            char = line[index]
            if quote == "'":
                if char == "'":
                    quote = None
                index += 1
                continue
            if char == '\\':
                index += 2
                continue
            if quote == '"':
                if char == '"':
                    quote = None
                index += 1
                continue
            if char in "'\"":
                quote = char
            elif char == '#' and (index == 0 or line[index - 1].isspace() or line[index - 1] in ';|&()<>'):
                if inline is not None:
                    inline[number] = line[index:]
                break
            elif line.startswith('<<', index) and not line.startswith('<<<', index) and (index == 0 or line[index - 1] != '<'):
                match = HEREDOC.match(line, index)
                if match:
                    pending.append((next(value for value in match.groups()[1:] if value is not None), bool(match[1])))
                    index = match.end()
                    continue
            index += 1
    return comments, code


######################################################################################################################################################
# shell_errors 関数
# shell本文にある関数の直前の説明を確認する。
# @param  text               : shellのソース
# @return 値                  : 説明が欠けた関数の行番号と名前の一覧
######################################################################################################################################################
def shell_errors(text):
    lines = text.splitlines()
    comments, code = shell_outline(text)
    errors = []
    for number, line in code.items():
        match = SHELL_FUNCTION.match(line)
        if match and not explanation(lines, number - 1, comments, (match[1] or match[2]) + ' 関数', len(line) - len(line.lstrip()), shell=True):
            errors.append((number, match[1] or match[2]))
    return errors


######################################################################################################################################################
# annotation_errors 関数
# 引数名の順序と、値を返さない関数の戻り値注釈を照合する。
# @param  text               : Pythonのソース
# @param  require_parameters : 引数注釈の省略を不合格にする指定
# @return 値                  : 行番号と違反内容の一覧
######################################################################################################################################################
def annotation_errors(text, require_parameters=False):
    tree = ast.parse(text)
    lines = text.splitlines()
    errors = []
    for node in ast.walk(tree):
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            continue
        start = min([node.lineno] + [item.lineno for item in node.decorator_list]) - 1
        end = node.lineno - 1
        while start and (not lines[start - 1].strip() or lines[start - 1].lstrip().startswith('#')):
            start -= 1
        block = '\n'.join(lines[start:end])
        declared = re.findall(r'(?m)^\s*#\s*@param\s+(\S+)', block)
        expected = [item.arg for item in node.args.posonlyargs + node.args.args]
        if node.args.vararg:
            expected.append(node.args.vararg.arg)
        expected.extend(item.arg for item in node.args.kwonlyargs)
        if node.args.kwarg:
            expected.append(node.args.kwarg.arg)
        actual = [item.lstrip('*') for item in declared if item not in ('-', 'なし')]
        if (declared or require_parameters) and actual != expected:
            errors.append((node.lineno, node.name + ': @paramの名前・数・順番'))
        pending, values = list(node.body), False
        while pending:
            item = pending.pop()
            if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
                continue
            if isinstance(item, (ast.Yield, ast.YieldFrom)):
                values = True
            if isinstance(item, ast.Return) and item.value is not None:
                if not isinstance(item.value, ast.Constant) or item.value.value is not None:
                    values = True
            pending.extend(ast.iter_child_nodes(item))
        returns = re.findall(r'(?m)^\s*#\s*@return\s+(.+)', block)
        if returns and not values and any(not re.match(r'(?:None|なし|戻らない|返らず)', value) for value in returns):
            errors.append((node.lineno, node.name + ': 値を返さない関数の@return'))
    return errors


######################################################################################################################################################
# java_annotation_errors 関数
# Javadocの引数順と、voidメソッドの戻り値注釈を照合する。
# @param  text               : Javaのソース
# @return 値                  : 行番号と違反内容の一覧
######################################################################################################################################################
def java_annotation_errors(text):
    errors = []
    for match in re.finditer(r'/\*\*(?:(?!\*/).)*\*/', text, re.S):
        tail = text[match.end():].lstrip()
        tail = re.sub(r'^(?:@[\w.]+(?:\([^\n]*\))?\s*)+', '', tail)
        signature = re.match(r'([\w<>,.?\[\] \n]+)\(([^)]*)\)\s*(?:throws [^{;]+)?[;{]', tail)
        if not signature:
            if '@param' in match[0] or '@return' in match[0]:
                errors.append((text[:match.start()].count('\n') + 1, 'Javadocの宣言を照合できません'))
            continue
        expected = []
        for argument in re.split(r',\s*(?![^<]*>)', signature[2]):
            if argument.strip():
                name = re.search(r'(\w+)\s*(?:\[\])?$', argument.strip())
                if name is None:
                    errors.append((text[:match.start()].count('\n') + 1, 'Java引数の解析失敗'))
                    continue
                expected.append(name[1])
        actual = re.findall(r'@param\s+(\S+)', match[0])
        void = bool(re.search(r'\bvoid\s+\w+\s*$', signature[1]))
        if actual and actual != expected or void and '@return' in match[0]:
            errors.append((text[:match.start()].count('\n') + 1, 'Javadocと宣言の不一致'))
    return errors


######################################################################################################################################################
# java_explanation_errors 関数
# 宣言直前のJavadocを調べ、既存の説明への追記は求めない。
# @param  text               : Javaのソース
# @return list               : Javadocがない宣言の行番号と名前
######################################################################################################################################################
def java_explanation_errors(text):
    errors = []
    pattern = r'(?m)^([ \t]*)(?:(?:public|protected|private|static|final|synchronized|default|abstract)\s+)*(?:[\w<>?,.\[\]]+\s+)+(\w+)\s*\([^;=]*?\)\s*(?:throws [^{;]+)?[;{]'
    for match in re.finditer(pattern, text):
        declaration = match[0].strip()
        if re.match(r'(?:return|new|throw|if|for|while|switch|catch)\b', declaration):
            continue
        prefix = text[:match.start()].rstrip()
        prefix = re.sub(r'(?:\s*@[^\n]+)+$', '', prefix).rstrip()
        if not prefix.endswith('*/'):
            errors.append((text[:match.start()].count('\n') + 1, match[2] + ': Javadocの欠落'))
    return errors


######################################################################################################################################################
# shell_annotation_errors 関数
# shellの位置引数を照合し、可変個数の入力は$@で区別する。
# @param  text               : shellのソース
# @return 値                  : 行番号と違反内容の一覧
######################################################################################################################################################
def shell_annotation_errors(text):
    lines = text.splitlines()
    _, code = shell_outline(text)
    spans, errors = [], []
    for number, line in code.items():
        match = SHELL_FUNCTION.match(line)
        if not match:
            continue
        indent = len(line) - len(line.lstrip())
        end = number
        for index in range(number, len(lines)):
            if index + 1 in code and re.match(r'^\s{' + str(indent) + r'}\}', lines[index]):
                end = index + 1
                break
        if end == number and not re.search(r'\{.*\}', line):
            errors.append((number, 'shell関数の範囲を照合できません'))
        spans.append((number, end))
    for start, end in spans:
        index = start - 2
        while index >= 0 and (not lines[index].strip() or lines[index].lstrip().startswith('#')):
            index -= 1
        block = '\n'.join(lines[index + 1:start - 1])
        declared = re.findall(r'(?m)^\s*#\s*@param\s+(\S+)', block)
        inner = {number for a, z in spans if start < a and z <= end for number in range(a, z + 1)}
        body = '\n'.join(value for number, value in code.items() if start <= number <= end and number not in inner)
        body = re.sub(r"'[^']*'", '', body)
        body = re.sub(r'\\.', '', body)
        returns = re.findall(r'(?m)^\s*#\s*@return\s+(\S+)', block)
        if re.search(r'\breturn\s+[0-9]', body) and returns == ['なし']:
            errors.append((start, '終了値を返すshell関数の@return'))
        positions = sorted(set(re.findall(r'\$\{?([1-9][0-9]*)', body)), key=int)
        expected = ['$' + number for number in positions]
        actual = [item for item in declared if item != 'なし']
        spread = bool(re.search(r'\$\{?[@*]', body))
        if spread and not expected:
            expected = ['$@']
        if actual == ['$@'] and spread:
            continue
        if declared and actual != expected:
            errors.append((start, 'shellの@paramと位置引数の不一致'))
    return errors


######################################################################################################################################################
# javascript_annotation_errors 関数
# Apps Scriptの名前付き・無名関数と、直前の注釈を照合する。
# @param  text               : Apps Scriptのソース
# @return 値                  : 行番号と違反内容の一覧
######################################################################################################################################################
def javascript_annotation_errors(text):
    masked = re.sub(
        r'"(?:\\.|[^"\\])*"|\'(?:\\.|[^\'\\])*\'|//[^\n]*|/\*.*?\*/',
        lambda match: ('0' if match[0][0] in "\"'" else ' ') +
        ''.join('\n' if char == '\n' else ' ' for char in match[0][1:]), text, flags=re.S
    )
    errors, spans = [], []
    for match in re.finditer(r'\bfunction\s*\w*\s*\(([^)]*)\)\s*\{', masked):
        level, end = 1, match.end()
        while end < len(masked) and level:
            level += int(masked[end] == '{') - int(masked[end] == '}')
            end += 1
        spans.append((match, end))
    lines = text.splitlines()
    for match, end in spans:
        line = text[:match.start()].count('\n')
        start = line - 1
        while start >= 0 and (not lines[start].strip() or lines[start].lstrip().startswith('//')):
            start -= 1
        block = '\n'.join(lines[start + 1:line])
        expected = [part.strip() for part in match[1].split(',') if part.strip()]
        declared = re.findall(r'(?m)^\s*//\s*@param\s+(\S+)', block)
        actual = [item for item in declared if item != 'なし']
        body = masked[match.end():end - 1]
        for inner, last in reversed(spans):
            if match.end() <= inner.start() < last < end:
                a, z = inner.start() - match.end(), last - match.end()
                body = body[:a] + ' ' * (z - a) + body[z:]
        returns = re.findall(r'(?m)^\s*//\s*@return\s+(\S+)', block)
        values = bool(re.search(r'\breturn[^\S\n]+[^;\s]', body))
        if declared and actual != expected or not values and any(value != 'なし' for value in returns):
            errors.append((line + 1, 'Apps Scriptの注釈と関数の不一致'))
    return errors


######################################################################################################################################################
# main 関数
# 公開対象の説明と引数注釈を照合し、不一致の場所を報告する。
# @param  -
# @return 0                  : 全て説明あり、1 : 欠落または読み込み・構文エラー
######################################################################################################################################################
def main():
    failures, checked = 0, 0
    paths = []
    for repository in (ROOT, ROOT.parent / 'Windows', ROOT.parent / 'Minecraft'):
        if not repository.is_dir():
            continue
        if (repository / '.git').is_dir():
            names = subprocess.run(
                ['git', '-C', str(repository), 'ls-files', '-z', '--cached', '--others', '--exclude-standard'],
                capture_output=True, check=True
            ).stdout.decode('utf-8').split('\0')
        else:
            names = [path.relative_to(repository).as_posix() for path in repository.rglob('*')]
        for name in sorted(set(names) - {''}):
            path = repository / name
            if path.name in ('fgo_main.py', 'rook-ceph-env.sh', 'settings_secret.yml', 'settings_input.yml', 'settings_secret.yaml') or path.is_symlink() or any(part in ('.git', 'target', '.venv', 'node_modules', 'logs') for part in Path(name).parts):
                continue
            if path.suffix in ('.py', '.sh', '.java', '.gs', '.cjs', '.js', '.yml', '.yaml', '.cfg', '.j2', '.css', '.html', '.sql', '.ps1') and path.is_file():
                paths.append((repository.name + '/' + name, path))
    for name, path in paths:
        checked += 1
        try:
            text = path.read_text(encoding='utf-8-sig')
            if path.suffix == '.py':
                errors = python_errors(text) + annotation_errors(text)
            elif path.suffix == '.sh':
                errors = shell_errors(text) + shell_annotation_errors(text)
            elif path.suffix == '.java':
                errors = java_annotation_errors(text) + java_explanation_errors(text)
            elif path.suffix in ('.js', '.cjs', '.gs'):
                errors = javascript_annotation_errors(text) if path.suffix == '.gs' else []
                lines = text.splitlines()
                for index, line in enumerate(lines):
                    match = re.match(r'^( *)(?:(?:export|async) +)*function +(\w+) *\(', line)
                    if match and (not index or not re.fullmatch(match[1] + r'// [^\s].*。', lines[index - 1])):
                        errors.append((index + 1, match[2]))

            else:
                errors = []
            errors += prose_errors(text, path.suffix)
            for number, function in errors:
                print(f'ERROR: {name}:{number}: {function}: 説明コメントの欠落または不一致')
            failures += len(errors)
        except (OSError, SyntaxError, tokenize.TokenError):
            print(f'ERROR: {name}: 読み込みまたは構文の確認に失敗しました')
            failures += 1
    versions = version_pattern(json.loads((ROOT / 'platforms/settings/versions.lock.json').read_text(encoding='utf-8')))
    for name in (*GUIDES, 'platforms/setup/tools/confirmation-test.md'):
        text = (ROOT / name).read_text(encoding='utf-8')
        errors = manual_errors(text, versions)
        if name in GUIDES:
            errors += guide_errors(text)
        for number, reason in errors:
            print(f'ERROR: {name}:{number}: {reason}')
            failures += 1
    print(f'Comment check: {checked} files, {failures} errors')
    return int(bool(failures))


if __name__ == '__main__':
    raise SystemExit(main())
