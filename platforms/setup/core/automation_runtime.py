######################################################################################################################################################
# ファイル   : automation_runtime.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Private input, bounded processes and atomic files for the setup entry points."""
from contextlib import contextmanager
from contextvars import ContextVar, copy_context
from concurrent.futures import ThreadPoolExecutor
import getpass
import json
import os
import re
from pathlib import Path
import socket
import subprocess
import tempfile
import urllib.request

import yaml
from security.ssh_keys import SetupError





_remaining = ContextVar('remaining', default=(None, None))
_diagnostics = None


######################################################################################################################################################
# configure_diagnostics 関数
# 伏せ字処理に必要な設定と所有者限定のログ保存先を登録する。
# @param  settings           : 秘密を伏せるための設定
# @param  folder             : ログを置くPath
# @return なし
# @error symlinkの保存先は拒否する。
######################################################################################################################################################
def configure_diagnostics(settings, folder):
    global _diagnostics
    folder.mkdir(mode=0o700, parents=True, exist_ok=True)
    if folder.is_symlink():
        raise SetupError('記録の保存先がsymlinkです')
    folder.chmod(0o700)
    _diagnostics = settings, folder


######################################################################################################################################################
# record_output 関数
# 失敗時の出力から秘密を除き、診断ログと最後のtask名を残す。
# @param  output             : stdoutとstderrを結合した出力
# @param  code               : 終了コードまたはtimeout識別子
# @return str                : 保存場所とtaskの案内。診断未設定なら空文字列
######################################################################################################################################################
def record_output(output, code):
    if not _diagnostics:
        return ''
    from core.private_output import redact
    settings, folder = _diagnostics
    safe = redact(output, settings)
    # Ansibleのno_logで詳細を隠しても、安全な文字に絞ったタスク名を残す。
    tasks = re.findall(r'^TASK \[([^\r\n]+)\]', safe, flags=re.M)
    import time
    path = folder / (time.strftime('%Y%m%d-%H%M%S') + f'-{time.time_ns()}.log')
    private_write(path, f'exit={code}\n' + safe)
    return f' 記録: {path}' + (f' 最後のtask: {tasks[-1]}' if tasks else '')


######################################################################################################################################################
# load_settings 関数
# アクセス権を確認して設定を読み、辞書形式だけを受け入れる。
# @param  path               : 秘密設定ファイルのパス
# @return dict               : 読み込んだ設定
# @error 公開権限、symlink、辞書以外の内容は停止する。
######################################################################################################################################################
def load_settings(path):
    path = Path(path)
    if path.is_symlink() or path.stat().st_mode & 0o077:
        raise SetupError('settings_secret.ymlは通常ファイルにして、権限を600にしてください')
    data = yaml.safe_load(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict):
        raise SetupError('設定ファイルの形式が正しくありません')
    from security.security_settings import removed_item
    message = removed_item(data)
    if message:
        raise SetupError(message)
    return data


######################################################################################################################################################
# control_plane 関数
# 管理対象のcontrol-planeが所定の1台であることを確認する。
# @param  settings           : node一覧を含む設定
# @return dict               : ubuntu-101のnode設定
# @error 複数台や別名の構成は拒否する。
######################################################################################################################################################
def control_plane(settings):
    nodes = settings.get('nodes', {}).get('control_plane', [])
    if len(nodes) != 1 or nodes[0].get('name') != 'ubuntu-101':
        raise SetupError('control_planeはubuntu-101の1台にしてください')
    return nodes[0]


######################################################################################################################################################
# require_controller 関数
# 誤ったホストやrootからの運用実行を拒否する。
# @param  settings           : 実行すべきユーザーとcontrol-planeの設定
# @return なし
# @note   名前とユーザーが一致した場合だけ戻る。
######################################################################################################################################################
def require_controller(settings):
    node = control_plane(settings)
    if socket.gethostname().split('.')[0] != node['name'] or os.geteuid() == 0:
        raise SetupError('ubuntu-101の管理ユーザーで実行してください')
    if getpass.getuser() != node.get('username', settings.get('username')):
        raise SetupError('実行ユーザーが設定と一致しません')


######################################################################################################################################################
# private_write 関数
# 所有者限定の一時ファイルを使い、内容を同期してから保存先へ置換する。
# @param  path               : 保存するファイルのパス
# @param  content            : UTF-8へ変換する文字列、または書き込むbytes
# @return なし
# @error 保存先のsymlinkと書き込み・同期・置換の失敗は呼び出し側へ伝える。
######################################################################################################################################################
def private_write(path, content):
    path = Path(path)
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if path.is_symlink():
        raise SetupError('保存先がsymlinkのため停止しました')
    fd, candidate = tempfile.mkstemp(dir=path.parent, prefix='.' + path.name + '-')
    try:
        with os.fdopen(fd, 'wb') as stream:
            stream.write(content.encode('utf-8') if isinstance(content, str) else content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(candidate, path)
        path.chmod(0o600)
    finally:
        Path(candidate).unlink(missing_ok=True)


######################################################################################################################################################
# stop_message 関数
# 出力先が閉じても遮断と保守の復帰を続ける。
######################################################################################################################################################
def stop_message(message, **options):
    try:
        print(message, flush=True, **options)
    except Exception:
        pass


######################################################################################################################################################
# parallel_failures 関数
# 各台に同じ期限を引き継ぎ、全台を試して失敗した対象を返す。
######################################################################################################################################################
def parallel_failures(tasks):
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = {name: pool.submit(copy_context().run, action) for name, action in tasks.items()}
        return [name for name, job in jobs.items() if job.exception() is not None]


######################################################################################################################################################
# time_limit 関数
# 全体の残り時間と、必要ならコマンド1回の上限を引き継ぐ。
######################################################################################################################################################
@contextmanager
def time_limit(seconds, *, per_command=None):
    token = _remaining.set((seconds, per_command))
    try:
        yield
    finally:
        _remaining.reset(token)


######################################################################################################################################################
# remaining 関数
# 期限を過ぎたら次の通信を始めない。
######################################################################################################################################################
def remaining(timeout):
    seconds, _ = _remaining.get()
    if seconds is None:
        return timeout
    left = seconds()
    if left <= 0:
        raise SetupError('閉鎖の制限時間を過ぎました')
    return min(left, timeout) if timeout is not None else left


######################################################################################################################################################
# command 関数
# 入力と出力を画面へ漏らさず子プロセスを実行し、許可した終了コードだけを成功にする。
# @param  args               : コマンドと引数の配列。秘密は含めない
# @param  data               : 標準入力へ渡すbytes。不要ならNone
# @param  cwd                : 実行フォルダ。Noneは継承
# @param  env                : 環境変数。Noneは継承
# @param  timeout            : 実行期限の秒数
# @param  accepted           : 正常として受け入れる終了コード
# @return CompletedProcess   : 成功した出力と終了コード
# @error 期限超過または異常終了は伏せ字済み記録を作り停止する。
######################################################################################################################################################
def command(args, *, data=None, cwd=None, env=None, timeout=3600, accepted=(0,)):
    _, cap = _remaining.get()
    if cap is not None:
        timeout = cap if timeout is None else min(timeout, cap)
    try:
        result = subprocess.run(args, input=data, cwd=cwd, env=env, capture_output=True, timeout=remaining(timeout))
    except subprocess.TimeoutExpired as error:
        detail = record_output((error.stdout or b'') + b'\n' + (error.stderr or b''), 'timeout')
        raise SetupError('処理が制限時間を超えました。' + detail) from None
    if result.returncode not in accepted:
        detail = record_output(result.stdout + b'\n' + result.stderr, result.returncode)
        raise SetupError(f'処理に失敗しました（終了コード {result.returncode}）。' + detail)
    return result


######################################################################################################################################################
# privileged 関数
# sudoersを変更せず、必要なパスワードを標準入力だけで渡して昇格実行する。
# @param  settings           : control-planeとsudo用パスワードの設定
# @param  args               : 昇格して実行するコマンド引数
# @param  data               : コマンドへ渡す標準入力のbytes
# @param  timeout            : 昇格実行の期限秒数
# @return CompletedProcess   : 成功したコマンドの結果
# @error 空欄・改行付きパスワード、sudo失敗、実行失敗を拒否する。
######################################################################################################################################################
def privileged(settings, args, *, data=b'', timeout=3600):
    node = control_plane(settings)
    password = str(node.get('password') or settings.get('password') or '')
    if not password or '\n' in password or '\r' in password:
        raise SetupError('control_planeのpasswordを記入してください')
    probe = subprocess.run(['sudo', '-kn', 'true'], capture_output=True, timeout=remaining(15))
    if probe.returncode == 0:
        argv, payload = ['sudo', '-n', *args], data
    else:
        argv, payload = ['sudo', '-k', '-S', '-p', '', *args], password.encode() + b'\n' + data
    return command(argv, data=payload, timeout=timeout)


######################################################################################################################################################
# NoRedirectクラス
# API認証情報を別の接続先へ転送しないため、HTTP転送を拒否する。
# @param  -                  : urllibのopenerへ登録して使用する
######################################################################################################################################################
class NoRedirect(urllib.request.HTTPRedirectHandler):
    ##################################################################################################################################################
    # redirect_requestメソッド
    # 転送先への接続を生成せず、その場で停止する。
    # @param  self               : HTTP転送ハンドラー
    # @param  req                : 転送元のHTTP要求
    # @param  fp                 : 応答のストリーム
    # @param  code               : 転送応答の状態コード
    # @param  msg                : 転送応答の説明
    # @param  headers            : 転送応答のヘッダー
    # @param  newurl             : 接続しない転送先
    # @return なし
    # @note   戻らない。SetupErrorを送出する。
    ##################################################################################################################################################
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise SetupError('APIの接続先が変更されたため停止しました')


######################################################################################################################################################
# github_api 関数
# GitHubの固定APIホストへ要求し、上限付きでJSON応答を読む。
# @param  path               : /で始まるAPI内のパス
# @param  token              : 認証token。空欄は認証なし
# @param  method             : HTTPメソッド
# @param  data               : JSON化する要求本文。Noneなら本文なし
# @return dict/list/None     : API応答。空の応答はNone
# @error 不正パス、転送、通信失敗や不正JSONは呼び出し側へ伝える。
######################################################################################################################################################
def github_api(path, token='', *, method='GET', data=None):
    if not path.startswith('/') or path.startswith('//'):
        raise SetupError('GitHub APIのパスが正しくありません')
    headers = {'Accept': 'application/vnd.github+json', 'X-GitHub-Api-Version': '2026-03-10', 'User-Agent': 'linux-initial-setup'}
    if token:
        headers['Authorization'] = 'Bearer ' + token
    if data is not None:
        headers['Content-Type'] = 'application/json'
    request = urllib.request.Request(
        'https://api.github.com' + path, method=method, headers=headers,
        data=json.dumps(data).encode() if data is not None else None
    )
    with urllib.request.build_opener(NoRedirect()).open(request, timeout=remaining(45)) as response:
        body = response.read(4 * 1024 * 1024)
        return json.loads(body) if body else None


######################################################################################################################################################
# require_no_maintenance 関数
# 再起動を挟む保守の中断を、プロセスのロックとは別に確認する。
######################################################################################################################################################
def require_no_maintenance(state, *, allow=()):
    for filename in (
        'upgrade-pending.json', 'containerd-pending.json', 'backup-pending.json', 'update-pending.json', 'credentials-pending.json',
        'resources-pending.json', 'settings-pending.json', 'resource-cleanup-pending.json', 'restore-pending.json', 'minecraft-control.json',
        'minecraft-backup-pending.json', 'minecraft/configuration-pending.json', 'monthly-restore-pending.json'
    ):
        if filename not in allow and (state / filename).exists():
            raise SetupError('中断した保守処理を先に同じ手順で再開してください')

