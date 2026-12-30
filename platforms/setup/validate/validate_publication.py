#!/usr/bin/env python3
######################################################################################################################################################
# ファイル   : validate_publication.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Check publication inputs without printing secret values. No network calls."""
import argparse
import hashlib
from pathlib import Path
import re
import subprocess
import sys

import yaml
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

ROOT = Path(__file__).resolve().parents[3]
PRIVATE_NAMES = re.compile(
    r'(^|/)(?!settings_secret_template\.yml$)[^/]*settings[^/]*\.(?:ya?ml[^/]*|bak|old|previous|tmp|backup)$|'
    r'(^|/)(settings_secret\.ya?ml|settings_input\.ya?ml|rook-ceph-env\.sh|'
    r'known_hosts[^/]*|id_(?:rsa|ed25519|git_rsa)|argo|kubeconfig|'
    r'[^/]*(?:password|token)[^/]*\.txt)$|'
    r'\.(?:pem|key|secret|kubeconfig|bak|tgz|zip)$|'
    r'(^|/)(?:logs|rook-reviewed|\.ssh|\.kube|\.claude|\.tmp-actionlint|target|__pycache__)/', re.I
)
PATTERNS = {
    'password-hash': re.compile(r'\$2[aby]\$[0-9]{2}\$[./A-Za-z0-9]{53}|\$(?:5|6)\$[./A-Za-z0-9$]{20,}'),
    'private-key': re.compile(r'-----BEGIN (?:OPENSSH |RSA |EC |DSA |ENCRYPTED )?PRIVATE KEY-----'),
    'github-token': re.compile(r'\b(?:gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{40,})\b'),
    'aws-access-key': re.compile(r'\b(?:AKIA|ASIA)[A-Z0-9]{16}\b'),
    'discord-webhook': re.compile(r'https://(?:\w+\.)?discord(?:app)?\.com/api/webhooks/\d{15,}/[A-Za-z0-9_-]{30,}'),
    'url-credentials': re.compile(r'https?://[^\s/@:]+:[^\s/@]+@'),
    'jwt': re.compile(r'\beyJ[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}\.[A-Za-z0-9_-]{15,}\b'),
}


EMAIL = re.compile(r'[\w.+-]{1,64}@([A-Za-z0-9.-]{1,190}\.[a-zA-Z]{2,})\b', re.ASCII)
PASSWORD = re.compile(r'(?im)^[ \t]*(?:-[ \t]*)?["\x27]?(?:\w{1,64}_)?(?:password|passwd)["\x27]?[ \t]*:[ \t]*([^\r\n]+)')
EXAMPLES = {'', 'null', '~', 'replace-me', 'ご自分の環境に合わせてください。'}


######################################################################################################################################################
# nested 関数
# YAMLの入れ子をたどり別名による循環は一度だけ調べる。
######################################################################################################################################################
def nested(document):
    seen, work = set(), [document]
    while work:
        value = work.pop()
        if id(value) in seen:
            continue
        seen.add(id(value))
        if isinstance(value, list):
            work.extend(value)
        if isinstance(value, dict):
            if value.get('kind') == 'Secret':
                fields = value.get('stringData', {})
                if value.get('data') or not isinstance(fields, dict) or any(v != 'replace-me' for v in fields.values()):
                    yield 'plaintext-kubernetes-secret'
            for key, item in value.items():
                if not (key == 'base-passwd' and re.fullmatch(r'[0-9.]+[a-z0-9.]*', str(item))) and re.search(r'(?i)(?:^|[_-])(?:password|passwd)$', str(key)) and item is not None and str(item) not in EXAMPLES:
                    if not re.fullmatch(r'\{\{[^{}]+\}\}', str(item)):
                        yield 'password-field'
                work.append(item)


######################################################################################################################################################
# private 関数
# 正式なテンプレートだけを設定名の除外対象にする。
######################################################################################################################################################
def private(name):
    templates = {
        'platforms/settings/settings_secret_template.yml', 'settings/settings_secret_template.yml'
    }
    return PRIVATE_NAMES.search(name) or (Path(name).name.lower() == 'settings_secret_template.yml' and name not in templates)


######################################################################################################################################################
# inspect 関数
# ファイル名と内容から公開不可の理由だけを返す。
# @param  name               : リポジトリ相対名
# @param  data               : 内容のbytes
# @return 値                  : 重複を除いた違反の種類。廃止した表形式は拒否する
######################################################################################################################################################
def inspect(name, data):
    errors = []
    if private(name):
        return ['private-file']
    if name.lower().endswith('.xlsx'):
        return errors + ['unsupported-spreadsheet']
    template = Path(name).name == 'settings_secret_template.yml'
    try:
        text = data.decode('utf-8-sig')
    except UnicodeDecodeError:
        return ['invalid-yaml'] if template else errors  # Binary assets require separate provenance review.
    if b'\r\n' in data and Path(name).suffix.lower() not in ('.svg', '.drawio'):
        errors.append('crlf-text')
    for label, pattern in PATTERNS.items():
        for match in pattern.finditer(text):
            # 指定した一つの模擬値だけを認め、試験ファイル全体を除外しない。
            if (
                label == 'url-credentials'
                and name == 'platforms/setup/validate/security/test_sanitize_repository_remote.py'
                and match.group() == 'https://' + 'token:secret@'
            ):
                continue
            errors.append(label)
    if re.search(r'(?:^|\.)(?:ini|env|properties|conf|toml|txt|cfg|example)(?:\.|$)', Path(name).name, re.I):
        for value in re.findall(r'(?im)^[ \t]*(?:export[ \t]+)?(?:\w{1,64}_)?(?:password|passwd|token|auth_key|api_key|secret|passphrase|webhook_url)[ \t]*=[ \t]*([^\r\n]*)', text):
            if value.strip().strip('"\'') not in EXAMPLES:
                errors.append('password-field')
    for match in PASSWORD.finditer(text):
        value = match[1].split(' #', 1)[0].strip().strip('"\'')
        if name.endswith('.py') and (value.startswith('str(') or (name == 'platforms/setup/validate/crosscutting/test_validate_settings.py' and value.rstrip(',').strip('"') in {'synthetic-controller-only', 'synthetic-database-root'})):
            continue
        if value not in EXAMPLES and not value.startswith(('#', '{{')):
            errors.append('password-field')
    if '@' in text:
        for match in EMAIL.finditer(text):
            domain = match[1].lower()
            if name == 'platforms/setup/validate/security/test_sanitize_repository_remote.py' and match[0] == 'secret@' + 'github.com':
                continue
            if match[0] == 'git@' + 'github.com' and text[match.end():].startswith((':', '/')):
                continue
            if name == 'platforms/setup/validate/maintenance/test_homepage_information.cjs' and match[0] == 'user@' + 'www.4gamer.net':
                continue
            if name == 'platforms/kubernetes/apps/homepage/site/fonts/game-OFL.txt' and hashlib.sha256(data).hexdigest() == 'f62ef357d3a1c3d27edd35a6e1ba350e8a8d13499797964eeadefbf0b3b15d1f':
                continue
            if domain not in {'example.com', 'example.org', 'example.net', 'users.noreply.github.com'} and not domain.endswith(('.invalid', '.test', '.example')):
                errors.append('personal-email')
    if name.lower().endswith(('.yml', '.yaml', '.json')):
        try:
            if template:
                blank = {'github.token', 'github.deploy_key_token', 'github.renovate_token', 'app_secrets.monitoring.discord_webhook_url'}
                work = [('', yaml.compose(text))]
                seen = set()
                while work:
                    prefix, node = work.pop()
                    if id(node) in seen:
                        return ['template-alias']
                    seen.add(id(node))
                    if isinstance(node, yaml.SequenceNode):
                        work.extend((prefix, child) for child in node.value)
                    if not isinstance(node, yaml.MappingNode):
                        continue
                    keys = set()
                    for key, value in node.value:
                        if not isinstance(key, yaml.ScalarNode) or key.value in keys or key.value == '<<':
                            return ['template-key']
                        keys.add(key.value)
                        path = prefix + key.value
                        if key.value == 'key' and (value.tag != 'tag:yaml.org,2002:str' or value.value != '~/.ssh/id_ed25519'):
                            errors.append('template-secret')
                        if path == 'discord.url' or re.search(r'(?i)(^|_)(password(_server[12])?|passwd|token|auth_key|passphrase|webhook_url)$', key.value):
                            expected = '' if path in blank else 'ご自分の環境に合わせてください。'
                            if value.tag != 'tag:yaml.org,2002:str' or value.value != expected:
                                errors.append('template-secret')
                        work.append((path + '.', value))
            for document in yaml.safe_load_all(text):
                errors.extend(nested(document))
        except (yaml.YAMLError, RecursionError):
            errors.append('invalid-yaml')
    return sorted(set(errors))


######################################################################################################################################################
# git 関数
# LinuxリポジトリのGit読み取り結果を取得する。
# @param  args               : Gitの引数
# @return 値                  : 標準出力のbytes。コマンド失敗は例外
######################################################################################################################################################
def git(*args):
    return subprocess.run(['git', '-C', str(ROOT), *args], capture_output=True, check=True).stdout


######################################################################################################################################################
# main 関数
# 作業資材または正確なindex内容を調べ、ファイル名と違反の種類を報告する。
# @param  -
# @return 値                  : 違反があればTrue、なければFalse
######################################################################################################################################################
def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--staged', action='store_true', help='Inspect exact index blobs, including already tracked files')
    args = parser.parse_args()
    indexed = False
    try:
        indexed = Path(git('rev-parse', '--show-toplevel').decode().strip()).resolve() == ROOT
    except (subprocess.CalledProcessError, FileNotFoundError):
        pass
    if args.staged and not indexed:
        parser.error('--staged requires a Git repository rooted at Linux')
    if indexed:
        flags = ['--cached'] if args.staged else ['--cached', '--others', '--exclude-standard']
        names = sorted(set(git('ls-files', '-z', *flags).decode().split('\0')) - {''})
    else:
        names = sorted(
            p.relative_to(ROOT).as_posix() for p in ROOT.rglob('*') if p.is_file()
            and not any(part in ('.git', '__pycache__', '.vscode', 'modernize', '.tmp-actionlint', '.claude', 'target', 'logs') for part in p.relative_to(ROOT).parts)
        )
    failures = 0
    for name in names:
        if private(name):
            print(f'FAIL {name}: private-file')
            failures += 1
            continue
        path = ROOT / name
        if args.staged:
            entry = git('ls-files', '-s', '--', name).decode()
            if entry.startswith(('120000 ', '160000 ')):
                print(f'FAIL {name}: link-or-submodule'); failures += 1; continue
            data = git('show', ':' + name)
        else:
            if path.is_symlink():
                print(f'FAIL {name}: symlink'); failures += 1; continue
            if not path.exists():
                continue
            data = path.read_bytes()
        for issue in inspect(name, data):
            print(f'FAIL {name}: {issue}')
            failures += 1
    print(f'Publication scan: {len(names)} files, {failures} findings (values never printed)')
    return bool(failures)

if __name__ == '__main__':
    sys.exit(main())
