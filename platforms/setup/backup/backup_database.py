######################################################################################################################################################
# ファイル   : backup_database.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""Logical MariaDB backup and an isolated restore using the exact running image."""
import hashlib
import json
import re
import time

from apps import kubectl, resource, sql
from core.operations_runtime import DATABASE
from security.ssh_keys import SetupError




NAMESPACE = 'mariadb-phpmyadmin'


######################################################################################################################################################
# names 関数
# SQLやdumpへ渡せる書式で、重複しない3件のDB名を取得する。
# @param  settings           : database1〜3を含む設定
# @return list               : 退避対象のDB名
# @error 重複や英数字・下線以外の名前は拒否する。
######################################################################################################################################################
def names(settings):
    result = [settings['databases']['database' + str(index)]['databasename'] for index in range(1, 4)]
    if len(set(result)) != len(result) or any(not re.fullmatch(r'[A-Za-z0-9_]+', name) for name in result):
        raise SetupError('退避する3件のDB名が正しくありません')
    return result


######################################################################################################################################################
# catalogue 関数
# 各DBのテーブル行数と列定義の指紋を集め、復元照合用の目録を作る。
# @param  settings           : 対象DBの設定
# @param  query              : SQLを実行して文字列を返す関数。検査DBへ差し替え可能
# @return dict               : DB名・テーブル名に対応する行数とschemaのSHA-256
# @error テーブル一覧や行数を確認できない場合は停止する。
######################################################################################################################################################
def catalogue(settings, query=sql):
    result = {}
    for database in names(settings):
        tables = query(f"SELECT TABLE_NAME FROM information_schema.tables WHERE TABLE_SCHEMA='{database}' AND TABLE_TYPE='BASE TABLE' ORDER BY TABLE_NAME;\n").split()
        if not tables or any(not re.fullmatch(r'[A-Za-z0-9_]+', table) for table in tables):
            raise SetupError('DBのテーブル一覧を確認できません')
        result[database] = {}
        for table in tables:
            count = query(f'SELECT COUNT(*) FROM `{database}`.`{table}`;\n').strip()
            if not count.isdigit():
                raise SetupError('DBの行数を確認できません')
            schema = query(f"SELECT COLUMN_NAME,COLUMN_TYPE,IS_NULLABLE,COALESCE(COLUMN_DEFAULT,'<null>'),EXTRA FROM information_schema.columns WHERE TABLE_SCHEMA='{database}' AND TABLE_NAME='{table}' ORDER BY ORDINAL_POSITION;\n")
            result[database][table] = {'rows': int(count), 'schema_sha256': hashlib.sha256(schema.encode()).hexdigest()}
    return result


######################################################################################################################################################
# export 関数
# 稼働中と同じimageを記録し、DB本体と利用者・権限を別々に暗号化退避する。
# @param  store              : 暗号化して保存するバックアップ保存先
# @param  run                : 退避世代
# @param  settings           : DB名と利用者の設定
# @return dict               : image、構造と行数の目録、利用者権限の指紋
# @error digest未固定や退避中の構造・行数変化は失敗にする。
######################################################################################################################################################
def export(store, run, settings):
    database_names = names(settings)
    deployment = resource('deployment', DATABASE, NAMESPACE)
    image = deployment['spec']['template']['spec']['containers'][0]['image']
    if not re.fullmatch(r'mariadb@sha256:[a-f0-9]{64}', image):
        raise SetupError('MariaDBの実行imageが固定digestではありません')
    before = catalogue(settings)
    prefix = ['kubectl', '-n', NAMESPACE, 'exec', 'deployment/' + DATABASE, '--', 'sh', '-ec']
    dump = 'MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mariadb-dump --user=root --single-transaction --routines --events --triggers --hex-blob --databases ' + ' '.join(database_names)
    store.export(run, 'database', prefix + [dump])
    store.export(run, 'database-users', prefix + ['MYSQL_PWD="$MYSQL_ROOT_PASSWORD" exec mariadb-dump --user=root --system=users --insert-ignore'])
    if catalogue(settings) != before:
        raise SetupError('退避中にDBの構造または行数が変わりました')
    return {'image': image, 'catalogue': before, 'accounts': accounts(settings), 'samples': sample_digests(before)}


######################################################################################################################################################
# accounts 関数
# 設定したDB利用者とrootの接続元条件・権限を照合用の指紋へまとめる。
# @param  settings           : DB利用者の設定
# @param  query              : 権限を読み取るSQL実行関数
# @return dict : user@hostをキーとするSHOW GRANTSのSHA-256
# @error 名前や接続元条件を安全にSQLへ組み込めない場合は停止する。
######################################################################################################################################################
def accounts(settings, query=sql):
    users = {'root', *[settings['databases']['database' + str(index)]['username'] for index in range(1, 4)]}
    result = {}
    for user in sorted(users):
        if not re.fullmatch(r'[A-Za-z0-9_]+', user):
            raise SetupError('退避するDBユーザー名が正しくありません')
        hosts = query(f"SELECT Host FROM mysql.user WHERE User='{user}' ORDER BY Host;\n").split()
        if not hosts or any(not re.fullmatch(r'[A-Za-z0-9_.:%-]+', host) for host in hosts):
            raise SetupError('DBユーザーの接続元条件を確認できません')
        for host in hosts:
            grants = query(f"SHOW GRANTS FOR '{user}'@'{host}';\n")
            result[user + '@' + host] = hashlib.sha256('\n'.join(sorted(grants.splitlines())).encode()).hexdigest()
    return result


######################################################################################################################################################
# restore_test 関数
# 隔離したMariaDBへ復元し、退避時の行数・列定義・権限が戻ることを確認する。
# @param  store              : 退避データを復号して転送する保存先
# @param  run                : 検査対象の退避世代
# @param  settings           : 検査で用いるDB名・管理者パスワード
# @param  database           : 退避時のimage、容量、目録、権限指紋
# @param  namespace          : linux-restore-で始まる専用namespace
# @param  evidence           : 対象別の実測を保存する辞書。省略時は照合だけ行う。
# @return str                : 検査用DBのPod名
# @error 検査資源の対象違い、起動失敗、照合不一致はデータを残して停止する。
######################################################################################################################################################
def restore_test(store, run, settings, database, namespace, *, evidence=None):
    if not namespace.startswith('linux-restore-'):
        raise SetupError('DBの復元検査先が専用namespaceではありません')
    name = 'database-check'
    annotation = {'linux-setup-run': run, 'linux-setup-purpose': 'database-restore'}
    objects = [
        {
            'apiVersion': 'v1', 'kind': 'PersistentVolumeClaim', 'metadata': {'name': name, 'namespace': namespace, 'annotations': annotation},
            'spec': {'accessModes': ['ReadWriteOnce'], 'storageClassName': 'cephfs-storage-class-retain', 'resources': {'requests': {'storage': database['size']}}}
        },
        {
            'apiVersion': 'v1', 'kind': 'Secret', 'metadata': {'name': name, 'namespace': namespace, 'annotations': annotation},
            'type': 'Opaque', 'stringData': {'password': settings['databases']['root_password']}
        },
        {
            'apiVersion': 'v1', 'kind': 'Pod', 'metadata': {'name': name, 'namespace': namespace, 'annotations': annotation},
            'spec': {
                'automountServiceAccountToken': False, 'restartPolicy': 'Never',
                'containers': [
                    {
                        'name': 'database', 'image': database['image'], 'args': ['--skip-networking', '--event-scheduler=OFF'],
                        'env': [{'name': 'MARIADB_ROOT_PASSWORD', 'valueFrom': {'secretKeyRef': {'name': name, 'key': 'password'}}}],
                        'volumeMounts': [{'name': 'data', 'mountPath': '/var/lib/mysql'}]
                    }
                ],
                'volumes': [{'name': 'data', 'persistentVolumeClaim': {'claimName': name}}]
            }
        }
    ]
    for value in objects:
        old = kubectl('-n', namespace, 'get', value['kind'], name, '--ignore-not-found', '-o', 'json').stdout
        if old:
            current = json.loads(old)
            if any(current['metadata'].get('annotations', {}).get(key) != value for key, value in annotation.items()):
                raise SetupError('同名のDB復元検査資源が別の処理のものです')
            if value['kind'] == 'Pod':
                from backup.backup_volumes import check_pod_safety
                check_pod_safety(current['spec'], value['spec'])
            if value['kind'] == 'Pod' and (
                current['spec'].get('hostNetwork') or current['spec'].get('initContainers')
                or current['spec']['volumes'] != value['spec']['volumes']
                or current['spec']['containers'] != value['spec']['containers']
            ):
                # コンテナの比較ではKubernetesの既定値も照合する。
                actual = current['spec']['containers']
                expected = value['spec']['containers']
                if (
                    len(actual) != 1 or any(actual[0].get(key) != expected[0][key] for key in ('name', 'image', 'args', 'env', 'volumeMounts'))
                    or current['spec'].get('hostNetwork') or current['spec'].get('initContainers') or current['spec']['volumes'] != value['spec']['volumes']
                ):
                    raise SetupError('DB復元検査Podの実行設定が違います')
        else:
            kubectl('create', '-f', '-', data=json.dumps(value).encode())
    kubectl('-n', namespace, 'wait', '--for=condition=Ready', 'pod/' + name, '--timeout=300s')
    prefix = ['kubectl', '-n', namespace, 'exec', '-i', name, '--', 'sh', '-ec']
    client = 'MYSQL_PWD="$MARIADB_ROOT_PASSWORD" exec mariadb --user=root --batch --skip-column-names'

    ##################################################################################################################################################
    # query 関数
    # 照合用のSQLを検査Podの標準入力へ送り、外部ネットワークなしで結果を読む。
    # @param  text               : 実行するSQL文字列
    # @return str                : 検査DBが返した標準出力
    ##################################################################################################################################################
    def query(text):
        return kubectl('-n', namespace, 'exec', '-i', name, '--', 'sh', '-ec', client, data=text.encode()).stdout.decode()
    for _ in range(90):
        probe = kubectl('-n', namespace, 'exec', '-i', name, '--', 'sh', '-ec', client, data=b'SELECT 1;\n', accepted=(0, 1))
        if probe.returncode == 0 and probe.stdout.strip() == b'1':
            break
        time.sleep(2)
    else:
        raise SetupError('復元検査用MariaDBが起動しません')
    present = query("SELECT COUNT(*) FROM information_schema.schemata WHERE SCHEMA_NAME='" + names(settings)[0] + "';\n").strip()
    if present == '0':
        store.restore(run, 'database', prefix + [client])
    # IF NOT EXISTSで取込みに使う新しいrootを保つ。
    # 初回の取込みが中断してもアプリのユーザーと権限を再設定できる。
    store.restore(run, 'database-users', prefix + [client])
    measured = catalogue(settings, query)
    if measured != database['catalogue']:
        raise SetupError('復元したDBのテーブル構造または行数が一致しません。検査データを残して停止します')
    if accounts(settings, query) != database['accounts']:
        raise SetupError('復元したDBの利用者と権限が一致しません')
    samples = sample_digests(measured, query) if 'samples' in database else {}
    if samples != database.get('samples', {}):
        raise SetupError('復元したDBの検体が一致しません')
    if evidence is not None:
        for index, db in enumerate(names(settings), 1):
            evidence[str(index)] = {'name': db, 'tables': measured[db], 'sample': samples.get(db)}
    return name


######################################################################################################################################################
# sample_digests 関数
# 各DBで先頭テーブルの内容を照合し、検体値そのものは保存しない。
######################################################################################################################################################
def sample_digests(tables, query=sql):
    samples = {}
    for db, rows in tables.items():
        table = sorted(rows)[0]
        if not all(re.fullmatch(r'[A-Za-z0-9_]+', value) for value in (db, table)):
            raise SetupError('検体に使うDB名またはテーブル名が不正です')
        result = query(f'CHECKSUM TABLE `{db}`.`{table}` EXTENDED;\n').split()
        if len(result) != 2 or result[0] != db + '.' + table or not result[1].isdigit():
            raise SetupError('DB検体の照合値が得られません')
        samples[db] = hashlib.sha256(result[1].encode()).hexdigest()
    return samples
