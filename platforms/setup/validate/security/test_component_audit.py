######################################################################################################################################################
# ファイル   : test_component_audit.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""配布物の代わりにメモリ内の小さな層と告知を使う。"""
import datetime as dt
import hashlib
import sqlite3
import struct
import io
import json
import os
from pathlib import Path
import sys
import tarfile
import tempfile
import unittest
import zipfile
from unittest.mock import patch
import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from security import component_audit as audit
from security import component_notice as notice
from security import security_health


######################################################################################################################################################
# ComponentTestsクラス
# 外部通信を使わず、版の取得から期限と通知まで確認する。
######################################################################################################################################################
class ComponentTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_reviewsメソッド
    # 同じ件数の入れ替え、再配布、期限切れは評価済みにしない。
    ##################################################################################################################################################
    def test_reviews(self):
        today = dt.date(2026, 12, 29)
        gaps = {'severity GO-example', 'demo:stable product version example', 'chart new'}
        row = dict(id='GO-example', ecosystem='Go', name='example', version='1', fixed=[], severity='unknown')
        image = dict(ref='demo:stable', digest='abc', manifest='def', packages=[])
        modules = {'abc': {'example': '1'}}
        rules = dict(reviewed=today.isoformat(), expires='2027-03-28', groups={})
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)

            ##########################################################################################################################################
            # check 関数
            # 毎回、その時点の版と告知から照合し直す。
            ##########################################################################################################################################
            def check(day=today):
                groups = audit.review_groups(gaps, [row], [image], modules)
                return audit.reviewed(groups, rules, day, root)
            self.assertFalse(check())
            rules['groups'] = json.loads((root / 'review-groups.json').read_bytes())
            for value in rules['groups'].values():
                value['reason'] = 'confirmed'
            self.assertEqual(check(), gaps - {'chart new'})
            self.assertFalse(check(dt.date(2027, 3, 28)))
            rules['expires'] = '2027-04-01'
            self.assertFalse(check())
            rules['expires'] = '2027-03-28'
            row['version'] = '2'
            self.assertEqual(check(), {'demo:stable product version example'})
            image['digest'] = 'changed'
            self.assertFalse(check())
            image['digest'] = 'abc'
            modules['abc']['example'] = '2'
            self.assertFalse(check())
            modules['abc']['example'] = '1'
            row['version'] = '1'
            gaps.remove('severity GO-example')
            row['id'] = 'GO-new'
            gaps.add('severity GO-new')
            self.assertEqual(check(), {'demo:stable product version example'})
            rules['groups']['image demo:stable']['reason'] = ' '
            self.assertFalse(check())

    ##################################################################################################################################################
    # test_review_statusメソッド
    # 評価済みの項目があっても、新しい未確認と取得失敗を分離する。
    ##################################################################################################################################################
    def test_review_status(self):
        now = dt.datetime(2026, 12, 29, tzinfo=dt.timezone.utc)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'images.json').write_bytes(b'[]')
            row = ('npm', 'example', '1')
            data = ({row: {'CVE-test'}}, {'CVE-test': {'affected': []}})
            with patch.object(audit, 'inventory', return_value={row}), patch.object(audit.osv, 'query', return_value=data), patch.object(audit, 'reviewed', return_value={'severity CVE-test'}), patch.object(audit, 'official') as official:
                result = audit.audit(root, now)
                self.assertEqual(result['accepted'], ['severity CVE-test'])
                self.assertEqual(result['status'], 'complete')
                self.assertEqual(result['unverified'], [])
                self.assertEqual(len(result['findings']), 1)
                official.side_effect = lambda catalog, errors, gaps: gaps.add('new')
                self.assertEqual(audit.audit(root, now)['status'], 'partial')
                official.side_effect = lambda catalog, errors, gaps: errors.append('network')
                failed = audit.audit(root, now)
                self.assertEqual(failed['errors'], ['network'])
                self.assertEqual(failed['status'], 'partial')

    ##################################################################################################################################################
    # test_first_deliveryメソッド
    # 初回に期限超過が重なっても一通にまとめ、翌日に繰り返さない。
    ##################################################################################################################################################
    def test_first_delivery(self):
        example = dict(name='demo', ecosystem='npm', version='1', severity='critical', fixed=['2'], deadline='2026-01-01T00:00:00Z', suppressed=False)
        rows = [dict(example, id='CVE-example-' + str(i)) for i in range(10000)]
        report = dict(status='complete', errors=[], accepted=['a'], unverified=[], findings=rows)
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            env = dict(GITHUB_OUTPUT=str(root / 'output'), GITHUB_STEP_SUMMARY=str(root / 'summary'))
            with patch.dict(os.environ, env), patch.object(notice, 'previous', return_value={}) as prior, patch.object(notice, 'notify') as send:
                for day in (1, 2, 3):
                    report['checked_at'] = f'2027-01-0{day}T00:00:00Z'
                    (root / 'result.json').write_text(json.dumps(report), encoding='utf-8')
                    notice.publish(root)
                    prior.return_value = json.loads((root / 'state.json').read_bytes())
                send.assert_called_once()
                self.assertIn('10000', send.call_args.args[0])
                self.assertLess(len(send.call_args.args[0]), 500)
                self.assertEqual(len(prior.return_value['seen']), len(rows))
                self.assertFalse((root / 'security-findings.json').exists())
                self.assertFalse((root / 'security-health.json').exists())
                report.update(status='partial', unverified=['new'])
                (root / 'result.json').write_text(json.dumps(report), encoding='utf-8')
                notice.publish(root)
                self.assertEqual(send.call_count, 2)
                self.assertIn('未確認 1 件', send.call_args.args[0])

    ##################################################################################################################################################
    # test_mavenメソッド
    # 依存の版を親と BOM から取得し、欠落を成功にしない。
    ##################################################################################################################################################
    def test_maven(self):
        pom = b'<project><dependencies><dependency><groupId>g</groupId><artifactId>a</artifactId><version>1</version></dependency></dependencies></project>'
        docs = {
            'a': b'<project><parent><groupId>g</groupId><artifactId>parent</artifactId><version>1</version></parent><dependencies><dependency><groupId>g</groupId><artifactId>b</artifactId></dependency></dependencies></project>',
            'parent': b'<project><dependencyManagement><dependencies><dependency><groupId>g</groupId><artifactId>bom</artifactId><scope>import</scope><version>2</version></dependency></dependencies></dependencyManagement></project>',
            'bom': b'<project><properties><v>3</v></properties><dependencyManagement><dependencies><dependency><groupId>g</groupId><artifactId>b</artifactId><version>${v}</version></dependency></dependencies></dependencyManagement></project>',
            'b': b'not xml'
        }
        rows, gaps = audit.maven.collect(pom, lambda key: docs[key[1]])
        self.assertIn(('Maven', 'g:b', '3'), rows)
        self.assertEqual(gaps, {'POM g:b:3'})

    ##################################################################################################################################################
    # test_layersメソッド
    # 入れ替え、削除、digest 不一致を別々に検出する。
    ##################################################################################################################################################
    def test_layers(self):
        files = {}
        for name in ('app/package.json', 'app/.wh.package.json'):
            stream = io.BytesIO()
            data = b'{"name":"abc","version":"1"}'
            with tarfile.open(fileobj=stream, mode='w:gz') as archive:
                entry = tarfile.TarInfo(name)
                entry.size = len(data)
                archive.addfile(entry, io.BytesIO(data))
            digest = 'sha256:' + hashlib.sha256(stream.getvalue()).hexdigest()
            stream.seek(0)
            audit.images.layer(stream, digest, files, set())
            if name == 'app/package.json':
                self.assertEqual(files[name], [('npm', 'abc', '1')])
        self.assertFalse(files)
        stream.seek(0)
        with self.assertRaises(ValueError):
            audit.images.layer(stream, 'wrong', {}, set())

    ##################################################################################################################################################
    # test_batchメソッド
    # 応答件数の不足とページの継続を確認する。
    ##################################################################################################################################################
    def test_batch(self):
        row = ('npm', 'example', '1')
        pages = iter([{'results': [{'next_page_token': 'next'}]}, {'results': [{'vulns': [{'id': 'GHSA-example'}]}]}])
        self.assertEqual(audit.osv.batch([row], lambda *args: next(pages)), {row: {'GHSA-example'}})
        errors = []
        self.assertEqual(audit.osv.lookup([row], errors, lambda *args: {'results': []}), {})
        self.assertTrue(errors)

    ##################################################################################################################################################
    # test_composerメソッド
    # Composer の配布一覧と lock を読み、開発用だけの依存を分ける。
    ##################################################################################################################################################
    def test_composer(self):
        files, gaps = {}, set()
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode='w:gz') as archive:
            for name in ('app/composer.lock', 'app/vendor/composer/installed.json'):
                data = b'{"packages":[{"name":"vendor/lib","version":"v1.2.3"}],"packages-dev":[{"name":"test/only","version":"1"}]}'
                entry = tarfile.TarInfo(name)
                entry.size = len(data)
                archive.addfile(entry, io.BytesIO(data))
        stream.seek(0)
        audit.images.layer(stream, 'sha256:' + hashlib.sha256(stream.getvalue()).hexdigest(), files, gaps)
        self.assertFalse(gaps)
        self.assertEqual(len(files), 2)
        for rows in files.values():
            self.assertEqual(rows, [('Packagist', 'vendor/lib', '1.2.3')])

    ##################################################################################################################################################
    # test_detailsメソッド
    # 全系列の版一覧をため込まず、撤回と修正版の根拠は残す。
    ##################################################################################################################################################
    def test_details(self):
        row = ('Debian:13', 'sample', '1')
        part = dict(package=dict(ecosystem=row[0], name=row[1]), versions=['1'], ranges=[])
        detail = dict(id='CVE-1', affected=[part, dict(package=dict(name='elsewhere'))], withdrawn='2026-12-20')
        response = dict(results=[dict(vulns=[dict(id='CVE-1')])])
        errors = []
        hits, details = audit.osv.query([row], errors, lambda path, body=None: response if body else detail)
        self.assertFalse(errors)
        self.assertEqual(hits[row], {'CVE-1'})
        self.assertEqual(details['CVE-1']['withdrawn'], detail['withdrawn'])
        self.assertEqual(details['CVE-1']['affected'], [dict(package=part['package'], ranges=[])])

    ##################################################################################################################################################
    # test_cloudメソッド
    # 版の異なる VM の一覧を流用しない。
    ##################################################################################################################################################
    def test_cloud(self):
        lock = json.loads((audit.ROOT / 'platforms/settings/versions.lock.json').read_bytes())
        gaps = set()
        rows = audit.cloud_packages(lock, gaps)
        self.assertIn(('Ubuntu:24.04:LTS', 'linux', '6.8.0-155.155'), rows)
        self.assertIn(('Ubuntu:24.04:LTS', 'openssh', '1:9.6p1-3ubuntu13.20'), rows)
        self.assertFalse(gaps)
        lock['extra']['cloud-image-url'] += '/changed'
        self.assertFalse(audit.cloud_packages(lock, gaps))
        self.assertEqual(gaps, {'cloud manifest'})

    ##################################################################################################################################################
    # test_product_versionメソッド
    # 同名タグを再配布したときに古い推定版を使い回さない。
    ##################################################################################################################################################
    def test_product_version(self):
        lock = json.loads((audit.ROOT / 'platforms/settings/versions.lock.json').read_bytes())
        name = 'github.com/git-lfs/git-lfs/v3'
        digest = next(k for k, v in lock['audit']['modules'].items() if name in v)
        images = [dict(ref='test', os='linux', digest=key, packages=[('Go', name, '(devel)')], gaps=[]) for key in (digest, 'changed')]
        with tempfile.TemporaryDirectory() as tmp, patch.object(audit, 'plugin', return_value=[]), patch.object(audit.maven, 'collect', return_value=(set(), set())), patch.object(audit, 'references', return_value=['test']), patch.object(audit.images, 'inspect_image', side_effect=images):
            for expected in (True, False):
                errors, gaps = [], set()
                rows = audit.inventory(errors, gaps, Path(tmp))
                self.assertFalse(errors)
                self.assertTrue(gaps)
                self.assertEqual(('Go', name, '3.8.1') in rows, expected)

    ##################################################################################################################################################
    # test_cvssメソッド
    # 配布元の等級を優先し、不完全なベクトルから判定しない。
    ##################################################################################################################################################
    def test_cvss(self):
        vector = 'CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H'
        score = dict(type='CVSS_V3', score=vector)
        self.assertEqual(audit.base_score(vector), 9.8)
        self.assertEqual(audit.base_score(vector.replace('S:U', 'S:C')), 10)
        self.assertEqual(audit.severity(dict(severity=[score]), []), 'critical')
        self.assertEqual(audit.severity(dict(severity=[score], database_specific=dict(severity='low')), []), 'low')
        self.assertEqual(audit.severity(dict(severity=[dict(type='CVSS_V3', score=vector[:-4])]), []), 'unknown')

    ##################################################################################################################################################
    # test_noticeメソッド
    # 初回、重複、抑止、期限切れと失敗後の再照合を確認する。
    ##################################################################################################################################################
    def test_notice(self):
        self.assertEqual({k: v * 3600 for k, v in audit.HOURS.items()}, security_health.DEADLINES)
        now = dt.datetime(2026, 12, 29, tzinfo=dt.timezone.utc)
        row = ('npm', 'next', '16.4.5')
        catalog = json.loads((audit.ROOT / 'platforms/settings/versions.lock.json').read_bytes())['audit']
        hits, details = {}, {}
        audit.supplement(catalog, {row}, hits, details)
        key = 'GHSA-8887-pcm3-cj28'
        self.assertIn(key, hits[row])
        item = audit.finding(row, key, details[key], [], now, set())
        self.assertEqual(item['fixed'], ['16.5.2'])
        self.assertEqual(item['deadline'], '2026-12-18T18:55:01.941000+00:00')
        self.assertFalse(item['provisional'])
        result = dict(status='partial', findings=[item], errors=[], unverified=['test'])
        fresh, trigger, changed, state = notice.changes(result, {})
        self.assertTrue(fresh and trigger and changed)
        self.assertEqual(notice.changes(result, state)[:3], ([], False, False))
        expires = dt.datetime(2027, 1, 31, tzinfo=dt.timezone.utc)
        for identifier in ('GHSA-7v27-pfr2-q832', key):
            for when in (now, expires - dt.timedelta(seconds=1), expires):
                muted = audit.finding(row, identifier, details[identifier], catalog['exceptions'], when, set())
                self.assertEqual(muted['suppressed'], when < expires)
        muted = audit.finding(row, key, details[key], catalog['exceptions'], now, set())
        state = notice.changes(dict(result, findings=[muted]), state)[3]
        self.assertEqual(notice.changes(result, state)[0], [item])

    ##################################################################################################################################################
    # test_officialメソッド
    # 公式一覧だけに掲載された告知も未確認として記録する。
    ##################################################################################################################################################
    def test_official(self):
        gaps, errors = set(), []
        with patch.object(audit.urllib.request, 'urlopen', return_value=io.BytesIO(b'/security/advisories/GHSA-new-item-here')):
            audit.official({'repositories': {'example/project': []}}, errors, gaps)
        self.assertEqual(gaps, {'example/project GHSA-new-item-here'})
        self.assertFalse(errors)

    ##################################################################################################################################################
    # test_redhatメソッド
    # RPM 一覧がない場合と Red Hat の告知系列を確認する。
    ##################################################################################################################################################
    def test_redhat(self):
        stream = io.BytesIO()
        with tarfile.open(fileobj=stream, mode='w:gz') as archive:
            data = b'\x7fELF\0libc.so.6-2.34-283.el9_8.x86_64.debug\0'
            entry = tarfile.TarInfo('lib64/libc.so.6')
            entry.size = len(data)
            archive.addfile(entry, io.BytesIO(data))
        files = {}
        stream.seek(0)
        audit.images.layer(stream, 'sha256:' + hashlib.sha256(stream.getvalue()).hexdigest(), files, set())
        self.assertEqual(files[entry.name], [('rpm', 'glibc', '0:2.34-283.el9_8')])
        _, package, version = files[entry.name][0]
        self.assertIn(('Red Hat:enterprise_linux:9::baseos', package, version), audit.images.redhat_streams('9.8', package, version))
        self.assertFalse(audit.images.redhat_libraries('libc.so.6', data[4:]))

    ##################################################################################################################################################
    # test_rpmメソッド
    # RPM の版とリリースを別々に読み取る。
    ##################################################################################################################################################
    def test_rpm(self):
        db = sqlite3.connect(':memory:')
        try:
            db.execute('CREATE TABLE Packages(blob BLOB)')
            payload = b'app\0' + b'5\0' + b'1\0'
            header = struct.pack('>II', 3, len(payload))
            for tag, offset in ((1000, 0), (1001, 4), (1002, 6)):
                header += struct.pack('>IIII', tag, 6, offset, 1)
            db.execute('INSERT INTO Packages VALUES (?)', (header + payload,))
            self.assertEqual(audit.images.rpm_packages(db.serialize()), [('rpm', 'app', '0:5-1')])
        finally:
            db.close()

    ##################################################################################################################################################
    # test_failureメソッド
    # 接続不能でも未確認を成功と記録しない。
    ##################################################################################################################################################
    def test_failure(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(audit, 'official'), patch.object(audit, 'inventory', side_effect=OSError('private')):
            result = audit.audit(Path(tmp), dt.datetime.now(dt.timezone.utc))
            self.assertEqual(result['status'], 'failed')
            self.assertNotIn('private', (Path(tmp) / 'result.json').read_text())

    ##################################################################################################################################################
    # test_inputsメソッド
    # chart の更新で古い対応表を使わず、PR からの起動を認めない。
    ##################################################################################################################################################
    def test_inputs(self):
        lock = json.loads((audit.ROOT / 'platforms/settings/versions.lock.json').read_bytes())
        self.assertEqual(lock['sources']['versions/sealed_secrets_chart']['index'], 'https://bitnami.github.io/sealed-secrets/index.yaml')
        game = json.loads((audit.ROOT / 'platforms/setup/confirmation/game/confirmation-game-lock.json').read_bytes())
        gaps = set()
        refs = audit.references(lock, game, gaps)
        self.assertFalse(gaps)
        self.assertIn('quay.io/cephcsi/cephcsi:v3.18.1', refs)
        self.assertIn(game['bedrock_image'], refs)
        php = lock['images']['phpmyadmin:5-apache']
        self.assertIn(php['pinned'], refs)
        self.assertTrue(php['pinned'].startswith('phpmyadmin@sha256:'))
        self.assertTrue(php['url'].endswith('/library/phpmyadmin/manifests/5-apache'))
        manifest = audit.ROOT / 'platforms/kubernetes/apps/mariadb-phpmyadmin/mariadb-phpmyadmin-phpmyadmin-deployment.yml'
        self.assertIn('image: ' + php['pinned'], manifest.read_text(encoding='utf-8'))
        self.assertIn('php/php-src', lock['audit']['repositories'])
        lock['versions']['rook_chart'] = 'changed'
        audit.references(lock, game, gaps)
        self.assertIn('chart rook_chart', gaps)
        workflow = yaml.safe_load((audit.ROOT / '.github/workflows/component-audit.yml').read_bytes())
        self.assertEqual(set(workflow[True]), {'schedule'})
        job = workflow['jobs']['audit']
        self.assertIn('LINUX_AUTOMATION', job['if'])
        self.assertEqual(job['permissions'], {'contents': 'read', 'actions': 'read'})
        gate = job['steps'][-1]['run']
        self.assertIn("report['unverified']", gate)
        self.assertIn("report['status'] != 'complete'", gate)
        catalog = lock['audit']['reviews']
        self.assertTrue(catalog['groups'])
        self.assertTrue(all(r['reason'].strip() and r['count'] > 0 and len(r['sha256']) == 64 for r in catalog['groups'].values()))
        guide = (audit.ROOT / 'docs/operations.md').read_text(encoding='utf-8')
        self.assertRegex(guide, r'(?m)^.*00:41.*component-audit\.yml')
        self.assertIn('CVSS 3.1', guide)
        self.assertNotIn('secrets', str(job['steps'][1]))
        self.assertIn('version-proposal.yml', str(workflow['jobs']['propose']))
        proposal = yaml.safe_load((audit.ROOT / '.github/workflows/version-proposal.yml').read_bytes())
        self.assertIn('audit_run', proposal[True]['workflow_dispatch']['inputs'])
        link = next(step for step in proposal['jobs']['propose']['steps'] if 'AUDIT_RUN' in step.get('env', {}))
        self.assertIn('^[0-9]+$', link['run'])
        self.assertIn('actions/runs/', link['run'])
        self.assertIn('body.md', link['run'])

    ##################################################################################################################################################
    # test_jar_digestメソッド
    # Maven の版情報がない JAR はファイル名で同一視しない。
    ##################################################################################################################################################
    def test_jar_digest(self):
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, 'w') as jar:
            jar.writestr('sample.class', b'synthetic')
        data = stream.getvalue()
        expected = {hashlib.sha256(data).hexdigest(): ['g:a', '1']}
        with patch.object(audit.images, 'jar_index', return_value=expected):
            self.assertEqual(audit.images.java_packages(data), [('Maven', 'g:a', '1')])
            self.assertEqual(audit.images.java_packages(data + b'changed'), [])
        self.assertIn(['org.scala-lang:scala-library', '2.13.1'], audit.images.jar_index().values())
