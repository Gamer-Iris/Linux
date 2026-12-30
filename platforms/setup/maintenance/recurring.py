######################################################################################################################################################
# ファイル   : recurring.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""実際の操作に続いて、反復を許可した観測と証跡の判定だけを行う。"""
import json
import time

from core.automation_runtime import private_write

WATCH = ('N05-01', 'N05-02', 'N05-06')
NETWORK = ('S08-01', 'S08-05')
PUBLIC = ('S08-02', 'S08-04')
HOSTS = ('H07-01', 'K07-01')
BACKUP = ('B09-01', 'B09-02')
EVENTS = {
    'weekly': HOSTS + NETWORK + WATCH + PUBLIC,
    'health': PUBLIC + BACKUP,
    'operations': WATCH + HOSTS,
    'apply-settings': NETWORK + WATCH + PUBLIC,
    'rotate-passwords': WATCH,
    'upgrade': NETWORK + PUBLIC,
    'update-containerd': NETWORK + PUBLIC,
    'sync-repository': HOSTS + NETWORK,
    'onboot': HOSTS[:1], 'home': HOSTS[:1], 'hosts': HOSTS[1:],
    'watch': WATCH, 'policy': NETWORK, 'publish': PUBLIC, 'refresh-gateway': PUBLIC,
    'placement': PUBLIC, 'degraded-daily': BACKUP[:1], 'degraded-minecraft': BACKUP[1:]
}


######################################################################################################################################################
# recorded 関数
# 実作業で採取した証跡の世代と時刻を保ち、再読で合格期限を延ばさない。
######################################################################################################################################################
def recorded(records, settings, state, number, started, anchor):
    folder, secret = records.storage(state)
    proof = records.load(folder, secret, number + '.json')
    if started is not None and proof['anchor']['started'] < started:
        return None, None
    if anchor is not None and proof['anchor'] != anchor:
        return None, None
    status = records.read(settings, state, number, expected=proof['anchor'])
    return status, proof['observed']


######################################################################################################################################################
# collect 関数
# 操作名を許可リストで絞り、実測がない定期照会では結果を作らない。
######################################################################################################################################################
def collect(settings, state, event, started=None, anchors=None):
    from confirmation.run import confirmation_automatic as auto, confirmation_results as results
    from confirmation.run import confirmation_evidence as evidence, confirmation_records as records
    rows = auto.history(settings, state).get('items', {})
    changed = {}
    for number in EVENTS[event]:
        if number in PUBLIC and not (state / 'production-published.json').is_file():
            continue
        try:
            if number in WATCH:
                if event == 'operations' and started is not None and rows.get(number, {}).get('at', 0) >= started:
                    continue
                value = evidence.observations(settings, state, (number,)).get(number)
                stamp = time.time()
            else:
                anchor = anchors[number] if anchors is not None else None
                if anchors is not None and not anchor:
                    raise ValueError('項目別の開始記録がありません')
                value, stamp = recorded(records, settings, state, number, started, anchor)
        except Exception:
            value, stamp = None, None
        if number not in WATCH and (value is None or stamp is None):
            if event in ('weekly', 'health'):
                continue
            value, stamp = None, time.time()
        if rows.get(number, {}).get('at', 0) >= stamp:
            continue
        result = auto.status(value)
        reason = '' if result == 'OK' else '反復確認の実測値または対象世代を確認してください'
        changed.setdefault(stamp, {})[number] = dict(status=result, reason=reason)
    for stamp, values in changed.items():
        private_write(state / 'confirmation-publication.json', json.dumps({'at': time.time()}))
        results.save_latest(settings, state, values, event, at=stamp)
    return {key: row['status'] for group in changed.values() for key, row in group.items()}


######################################################################################################################################################
# observe 関数
# 確認側が未接続でも実作業を繰り返さず、不足した観測を区別する。
######################################################################################################################################################
def observe(settings, state, event, *, started=None, anchors=None):
    if event not in EVENTS:
        return {}
    try:
        values = collect(settings, state, event, started, anchors)
        problems = sorted(key for key, value in values.items() if value not in ('OK', '対象なし'))
        if problems:
            from confirmation.run.confirmation_automatic import notice
            notice(settings, state, '反復確認に未解決の項目があります ' + ','.join(problems))
        return values
    except ImportError:
        print('反復確認の読取り関数が未接続です', flush=True)
    except Exception:
        print('反復確認の記録または通知が未完了です', flush=True)
    return {}


######################################################################################################################################################
# begin 関数
# 作業元で項目ごとに開始し、同じ作業の識別子と世代を引き継ぐ。
######################################################################################################################################################
def begin(settings, state, event, run, generation):
    from confirmation.run import confirmation_records as records
    if event not in ('home', 'onboot', 'hosts', 'policy', 'placement', 'degraded-daily', 'degraded-minecraft', 'watch'):
        raise ValueError('実測を開始できない操作です')
    started = time.time()
    anchors = {key: records.begin(settings, state, key, run, generation) for key in EVENTS[event] if key not in WATCH}
    return dict(event=event, started=started, anchors=anchors, run=run, generation=generation)


######################################################################################################################################################
# finish 関数
# 同じ作業の実測だけを保存し、欠測した項目は過去の成功で補わない。
######################################################################################################################################################
def finish(settings, state, context, facts):
    from confirmation.run import confirmation_records as records
    event, started = context['event'], context['started']
    anchors = context['anchors']
    expected = set(EVENTS[event]) - set(WATCH)
    if set(anchors) != expected or set(facts) - expected:
        raise ValueError('実測項目が操作と一致しません')
    for key, anchor in anchors.items():
        if anchor['item'] != key or anchor['started'] < started or any(anchor[k] != context[k] for k in ('run', 'generation')):
            raise ValueError('作業または世代が異なります')
    for key, data in facts.items():
        records.finish(settings, state, anchors[key], data)
    return observe(settings, state, event, started=started, anchors={key: anchors[key] for key in facts})
