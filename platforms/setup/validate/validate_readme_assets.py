#!/usr/bin/env python3
######################################################################################################################################################
# ファイル   : validate_readme_assets.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""README内のrepository相対パスが実資材と一致することを検証する。"""

from __future__ import annotations

import pathlib
import re
import sys
import shlex
import shutil
import subprocess
import unicodedata
from urllib.parse import unquote


ROOT = pathlib.Path(__file__).resolve().parents[3]
README = ROOT / "README.md"
PATH_PATTERN = re.compile(r"`((?:platforms|\.github|\.config)/[^`<>{}*]+)`")
GENERATED_PATHS = {
    "platforms/setup/logs",
    "platforms/setup/logs",
    "platforms/kubernetes/apps/secrets",
    "platforms/settings/settings_secret.yml",
}
REPOSITORY_FILES = [
    *sorted((ROOT / "platforms/kubernetes").glob("argo-cd-apps-deployment*.yml")),
    ROOT / "platforms/setup/roles/control_plane/tasks/apps_base.yml",
]


######################################################################################################################################################
# folder_errors 関数
# 登録対象の各フォルダと手順書にある最も近い親の説明行を照合する。
######################################################################################################################################################
def folder_errors(names, text):
    lines = text.splitlines()
    header = '| フォルダ | 役割 | 新しい資材を加えるとき |'
    errors = []
    for name in names:
        if name.startswith('platforms/applications/') and (not name.startswith('platforms/applications/minecraft/greetmate/') or pathlib.PurePosixPath(name).suffix in ('.js', '.cjs', '.py', '.css', '.html')):
            errors.append('Java開発以外の資材があります: ' + name)
    if lines.count(header) != 1:
        return ['フォルダ表の列がありません']
    rows = []
    for line in lines[lines.index(header):]:
        if not line.startswith('|'):
            break
        rows.append(line)
    declared = set()
    for line in rows[2:]:
        cells = [cell.strip() for cell in line.strip('|').split('|')]
        if len(cells) != 3 or not all(cells) or not re.fullmatch(r'`[^`*]+`', cells[0]):
            errors.append('フォルダ表の行が不正です')
            continue
        name = cells[0].strip('`')
        if name in declared or name == '.' or '..' in pathlib.PurePosixPath(name).parts:
            errors.append('重複または不正なフォルダ行: ' + name)
        declared.add(name)
    folders = set()
    for name in names:
        for parent in pathlib.PurePosixPath(name).parents:
            if parent.as_posix() != '.':
                folders.add(parent.as_posix())
    errors.extend('未登録のフォルダ行: ' + name for name in declared - folders)
    for folder in sorted(folders):
        parents = [folder, *(p.as_posix() for p in pathlib.PurePosixPath(folder).parents)]
        if not any(parent in declared for parent in parents):
            errors.append('説明のないフォルダ: ' + folder)
        if pathlib.PurePosixPath(folder).parent.as_posix() in ('platforms', 'platforms/setup', 'platforms/setup/validate') and folder not in declared:
            errors.append('機能の説明行がない: ' + folder)
    return errors


######################################################################################################################################################
# publication_names 関数
# 登録済みの一覧を優先し、登録前の独立した写しだけ候補一覧を使う。
######################################################################################################################################################
def publication_names(repository):
    listed = subprocess.run(['git', '--no-optional-locks', '-C', str(repository), 'ls-files', '-z', '--cached'], capture_output=True, check=True).stdout.decode('utf-8').split('\0')
    names = [name for name in listed if name]
    if not names and not (repository / '.git/index').exists():
        # 登録前の独立した写しでは、除外対象以外の全候補を照合する。
        candidates = subprocess.check_output(['git', '--no-optional-locks', '-C', str(repository), 'ls-files', '-z', '--others', '--exclude-standard'])
        names = [name for name in candidates.decode('utf-8').split('\0') if name]
    return names


######################################################################################################################################################
# main 関数
# 手順書の構造・参照先・コマンド構文とGitOps参照設定を検査する。
# @param  -
# @return 値                  : 0: 合格、1: 文書不整合または必要なBashなし
######################################################################################################################################################
def main() -> int:
    documents = [README, *sorted((ROOT / "docs").glob("*.md")), ROOT / "platforms/setup/tools/confirmation-test.md"]
    errors = []
    for repository, heading in ((ROOT, '## 実装の参照先'), (ROOT.parent / 'Windows', '## 資材の配置')):
        if not (repository / 'README.md').is_file():
            continue
        names = publication_names(repository)
        errors.extend('登録ファイルがありません: ' + name for name in names if not (repository / name).is_file())
        document = (repository / 'README.md').read_text(encoding='utf-8')
        if document.splitlines().count(heading) != 1:
            errors.append('フォルダ表の章がありません: ' + repository.name)
        else:
            section = re.split(r'^#{1,2} ', document.split(heading, 1)[1], maxsplit=1, flags=re.M)[0]
            errors.extend(folder_errors(names, section))
    allowed_markdown = {"README.md", "docs/setup.md", "docs/operations.md", "docs/minecraft.md", "platforms/setup/tools/confirmation-test.md"}
    actual_markdown = {
        path.relative_to(ROOT).as_posix()
        for path in ROOT.rglob("*")
        if path.is_file() and path.suffix.lower() == ".md"
        and ".git" not in path.relative_to(ROOT).parts
    }
    for unexpected in sorted(actual_markdown - allowed_markdown):
        errors.append(f"Forbidden Markdown file: {unexpected}")
    for missing_document in sorted(allowed_markdown - actual_markdown):
        errors.append(f"Missing required Markdown file: {missing_document}")
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 1
    bash = shutil.which("bash")
    if not bash and pathlib.Path("C:/Program Files/Git/bin/bash.exe").is_file():
        bash = "C:/Program Files/Git/bin/bash.exe"
    if not bash:
        print("ERROR: READMEのコマンド構文検証にBashが必要です", file=sys.stderr)
        return 1
    for document in documents:
        body = document.read_text(encoding="utf-8")
        if sum(line.startswith("```") for line in body.splitlines()) % 2:
            errors.append(f"Unclosed code fence: {document}")
        if body.count("<details>") != body.count("</details>"):
            errors.append(f"Unclosed details: {document}")
        for link in re.findall(r"\]\(([^)]+)\)", body):
            if "://" in link or link.startswith("mailto:"):
                continue
            expected_result = "../" * (len(document.relative_to(ROOT).parts) + 1) + "blob/test-result/confirmation-test-result.csv"
            if link == expected_result or (document == README and link == "../../actions/workflows/confirmation-production.yml/badge.svg?branch=main"):
                continue
            filename, _, anchor = unquote(link).partition("#")
            destination = (document.parent / filename).resolve() if filename else document
            if not destination.is_file():
                errors.append(f"Missing link: {document.name}: {link}")
                continue
            if anchor:
                linked = destination.read_text(encoding="utf-8")
                anchors = set(re.findall(r'<a id="([^"]+)"', linked))
                for title in re.findall(r"^#{1,6} (.+)$", linked, re.M):
                    slug = ''.join(c for c in title.lower() if c in ' -_' or not unicodedata.category(c).startswith(('P', 'S')))
                    anchors.add(slug.replace(' ', '-'))
                if anchor not in anchors:
                    errors.append(f"Missing anchor: {document.name}: {link}")
        # Bashのコード例ごとに作業フォルダを追跡し、リポジトリ直下からの指定には-Cを求める。
        for block in re.findall(r"```bash\n(.*?)```", body, re.S):
            syntax = subprocess.run(
                [bash, "-n"], input=block, text=True,
                encoding="utf-8", capture_output=True, timeout=10
            )
            if syntax.returncode:
                errors.append(f"Invalid Bash example: {document.name}: {syntax.stderr.strip()}")
            cwd = "."
            for line in block.splitlines():
                if line.startswith("cd ~/Linux"):
                    cwd = line[len("cd ~/Linux"):].strip('/') or "."
                if line.startswith("git ") and 'platforms/' in line:
                    words = shlex.split(line)
                    if cwd != "." and "-C" not in words:
                        errors.append(f"Git pathspec relative to {cwd}: {document.name}: {line}")
    if errors:
        for error in errors:
            print(error, file=sys.stderr)
        return 1
    text = "\n".join(p.read_text(encoding="utf-8") for p in documents)
    missing: list[str] = []
    for raw in sorted(set(PATH_PATTERN.findall(text))):
        candidate = raw.rstrip("/.,:;")
        if candidate in GENERATED_PATHS:
            continue
        if not (ROOT / candidate).exists():
            missing.append(candidate)
    if missing:
        for candidate in missing:
            print(f"ERROR: README参照先が存在しません: {candidate}", file=sys.stderr)
        return 1
    repository_text = "\n".join(path.read_text(encoding="utf-8") for path in REPOSITORY_FILES)
    if "git@github.com:" in repository_text:
        print("ERROR: Argo CD must use public HTTPS without a Deploy Key", file=sys.stderr)
        return 1
    apps_base = REPOSITORY_FILES[-1].read_text(encoding="utf-8")
    for required in ("github.owner", "github.repo"):
        if not any(required in expression for expression in re.findall(r"{{(.*?)}}", apps_base, re.S)):
            print(f"ERROR: Argo CD Repository登録が設定値を参照していません: {required}", file=sys.stderr)
            return 1
    if "allow_unverified_latest" in text:
        print("ERROR: READMEに旧版の任意最新版フラグが残っています", file=sys.stderr)
        return 1
    print("README local asset references: OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
