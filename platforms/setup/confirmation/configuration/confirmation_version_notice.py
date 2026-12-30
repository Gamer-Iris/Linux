######################################################################################################################################################
# ファイル   : confirmation_version_notice.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""版の確認が実際に送ったDiscord通知を、その応答IDで読み直す。"""
import io
import json
import re
import uuid
import urllib.parse
import urllib.request
from unittest.mock import patch

from security.ssh_keys import SetupError


######################################################################################################################################################
# Responseクラス
# 実応答の内容を呼出し元へ返し、送信を二度行わない。
######################################################################################################################################################
class Response(io.BytesIO):
    status = 200


######################################################################################################################################################
# observe 関数
# 本体の通知を実送信し、そのメッセージだけを読み直して結果に結び付ける。
######################################################################################################################################################
def observe(settings, state):
    from versions import version_health
    from confirmation.recovery.confirmation_operations import private_json
    base = settings.get('discord', {}).get('url', '')
    from core.automation_runtime import private_write
    journal = state / 'confirmation-version-notice.json'
    if journal.exists() or journal.is_symlink():
        record = private_json(journal)
        if record.get('schema') != 1 or not re.fullmatch('test-[a-f0-9]{32}', record.get('test_run', '')):
            raise SetupError('通知試験の記録の所属を確認できません')
    else:
        record = {'schema': 1, 'test_run': 'test-' + uuid.uuid4().hex, 'proposals': [], 'drift_seen': False, 'drift_cleared': False}
    current_path = state / 'version-health.json'
    previous_health = private_json(current_path) if current_path.exists() else {}
    received = []
    failures = []
    original = urllib.request.urlopen

    ##################################################################################################################################################
    # deliver_result 関数
    # 設定済み通知先だけへwaitを付け、実際の本文と同じメッセージの存在を確認する。
    ##################################################################################################################################################
    def deliver_result(request, *args, **kwargs):
        if not isinstance(request, urllib.request.Request) or request.full_url != base or request.get_method() != 'POST':
            return original(request, *args, **kwargs)
        parts = urllib.parse.urlsplit(base)
        if parts.scheme != 'https' or parts.hostname not in ('discord.com', 'discordapp.com') or not parts.path.startswith('/api/webhooks/'):
            raise SetupError('通知の照合先が不正です')
        query = dict(urllib.parse.parse_qsl(parts.query))
        query['wait'] = 'true'
        url = urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(query)))
        outgoing = urllib.request.Request(url, data=request.data, headers=dict(request.header_items()))
        with original(outgoing, *args, **kwargs) as response:
            if response.status != 200 or response.url != url:
                raise SetupError('通知の実受信を確認できません')
            raw = response.read(1024 * 1024 + 1)
        if len(raw) > 1024 * 1024:
            raise SetupError('通知応答が大きすぎます')
        message = json.loads(raw)
        identifier = message.get('id', '')
        if not identifier.isdigit() or message.get('content') != json.loads(request.data)['content']:
            raise SetupError('通知の本文が一致しません')
        read_url = urllib.parse.urlunsplit(parts._replace(path=parts.path.rstrip('/') + '/messages/' + identifier, query=''))
        with original(read_url, timeout=20) as response:
            if response.status != 200 or response.url != read_url:
                raise SetupError('受信した通知を読み直せません')
            value = json.loads(response.read(1024 * 1024))
        if value.get('id') != identifier or value.get('content') != message['content']:
            raise SetupError('通知の再取得結果が違います')
        received.append(message['content'])
        return Response(raw)

    ##################################################################################################################################################
    # deliver 関数
    # 本体が通知例外を処理しても、確認側では読取失敗を忘れない。
    ##################################################################################################################################################
    def deliver(request, *args, **kwargs):
        try:
            return deliver_result(request, *args, **kwargs)
        except Exception:
            failures.append(True)
            raise

    from maintenance import health_operations
    original_notify = health_operations.security_notify

    ##################################################################################################################################################
    # notify 関数
    # 中継の同じ送信の受信記録を確認する。
    ##################################################################################################################################################
    def notify(configuration, action, status, details=''):
        if not configuration.get('appnotice', {}).get('enabled', False):
            return original_notify(configuration, action, status, details)
        try:
            health_operations.notify(configuration, action, status, details, receipt=True)
            received.append('linux-' + action + ' ' + status + ' ' + details)
        except Exception:
            failures.append(True)
            raise
    with patch.object(urllib.request, 'urlopen', side_effect=deliver), patch.object(health_operations, 'security_notify', side_effect=notify):
        version_health.check(settings, state)
    if failures:
        raise SetupError('通知の送信または再取得が途中で失敗しました')
    current = private_json(current_path) if current_path.exists() else {}
    for content in received:
        if content.startswith('linux-version-proposal FAILED '):
            category = 'failed'
        elif content.startswith('linux-version-proposal END ') and current.get('run') and current.get('conclusion') == 'success':
            category = 'available' if current.get('pulls') else 'unchanged'
        else:
            category = None
        if category and category not in record['proposals']:
            record['proposals'].append(category)
        if content.startswith('linux-version-drift WARNING ') and current.get('drift'):
            record['drift_seen'] = True
    if record['drift_seen'] and current.get('drift') == [] and current != previous_health and re.fullmatch('[a-f0-9]{40}', current.get('revision', '')):
        record['drift_cleared'] = True
    private_write(journal, json.dumps(record))
    proposal_ok = set(record['proposals']) == {'failed', 'available', 'unchanged'}
    drift_ok = record['drift_seen'] and record['drift_cleared']
    return {
        'O06-03': {'status': 'OK' if proposal_ok else '未確認', 'reason': '提案あり・なし・失敗の同じ試験の実通知を再取得' if proposal_ok else '提案あり・なし・失敗の実通知がまだ揃っていません', 'evidence': record['test_run']},
        'O09': {'status': 'OK' if drift_ok else '未確認', 'reason': '実際の版のずれの受信と、その後の解消を照合' if drift_ok else '版のずれの実通知と、その後の解消がまだ揃っていません', 'evidence': record['test_run']}
    }


######################################################################################################################################################
# cleanup 関数
# 同じ試験の通知照合記録だけを回収し、運用記録と通知自体は残す。
######################################################################################################################################################
def cleanup(state):
    from confirmation.recovery.confirmation_operations import private_json
    path = state / 'confirmation-version-notice.json'
    if not path.exists() and not path.is_symlink():
        return
    record = private_json(path)
    if record.get('schema') != 1 or not re.fullmatch('test-[a-f0-9]{32}', record.get('test_run', '')):
        raise SetupError('通知試験の記録の所属を確認できません')
    path.unlink()
    if path.exists():
        raise SetupError('通知試験の記録が残っています')
