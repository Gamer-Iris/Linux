######################################################################################################################################################
# ファイル   : test_confirmation_repository.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""外部に接続せず、必須検査と変更・取消しの照合を確認する。"""
import base64
import contextlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import yaml
sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from confirmation.run import confirmation_repository as repository

ORIGINAL = b'apiVersion: apps/v1\nkind: Deployment\nmetadata:\n  name: homepage\n  namespace: homepage\nspec:\n  replicas: 1\n'
SETTINGS = {'github': {'owner': 'test-owner', 'repo': 'test-repo'}}


######################################################################################################################################################
# RepositoryTestsクラス
# 変更と取消しの両方で、取込みと稼働中の状態を照合する。
######################################################################################################################################################
class RepositoryTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_existing_pairメソッド
    # レビューなしでの合格、検査の失敗や欠測、配置の競合を確認する。
    ##################################################################################################################################################
    def test_existing_pair(self):
        from confirmation.run.confirmation_suite import catalog
        from security.github_rules import CHECKS
        phase = next(item['phase'] for item in catalog() if item['id'] == 'O04-01')
        with tempfile.TemporaryDirectory() as folder, contextlib.ExitStack() as stack:
            state = Path(folder)
            stack.enter_context(patch.object(repository, 'private_json', side_effect=lambda path: json.loads(path.read_text())))
            write = stack.enter_context(patch.object(repository, 'private_write', wraps=repository.private_write))
            api = stack.enter_context(patch.object(repository, 'github_api'))
            resources = stack.enter_context(patch.object(repository, 'resource'))
            base = repository.prefix(SETTINGS)
            one, two, three = ('1' * 40, '2' * 40, '3' * 40)
            changed = repository.annotate(ORIGINAL, 'test-' + 'a' * 32)
            files = {one: ORIGINAL, two: changed, three: ORIGINAL}
            for key, old, new, head in [('O04-01', one, two, 'a' * 40), ('O04-02', two, three, 'b' * 40)]:
                status = dict(sync=dict(status='Synced', revision=new), health=dict(status='Healthy'), history=[dict(revision=old), dict(revision=new)])
                pull = dict(merged_at='now', merge_commit_sha=new, base=dict(ref='main'), head=dict(sha=head))
                runs = [dict(name=name, status='completed', conclusion='success', head_sha=head, app=dict(id=15368)) for name in CHECKS]
                query = base + '/commits/' + head + '/check-runs?filter=latest&per_page=100'
                replies = {base + '/commits/' + new + '/pulls': [pull]}
                for sha, body in files.items():
                    replies[base + '/contents/' + repository.PATH + '?ref=' + sha] = dict(encoding='base64', sha=sha, content=base64.b64encode(body).decode())
                api.side_effect = replies.__getitem__
                mismatches = {'unmerged': dict(merged_at=None), 'branch': dict(base=dict(ref='other')), 'version': dict(merge_commit_sha=old)}
                cases = dict.fromkeys([*mismatches, 'missing', 'other', 'pending', 'duplicate', 'source'])
                cases.update(extra=False, outside=False, intervening=False, unrelated=False, renamed=False)
                cases.update(unreadable=None, no_files=None, limit=None, no_parent=None, absent=None, stale=None)
                cases.update(zero=None, updating=None, surplus=None, scaled_down=None, missing_generation=None, progressing=None)
                cases.update(failure=False, skipped=False, conflict=False, single=True, normal=True)
                for fault, expected in cases.items():
                    with self.subTest(item=key, fault=fault):
                        rows = [dict(row) for row in runs]
                        replies[base + '/commits/' + new + '/pulls'] = [dict(pull, **mismatches.get(fault, {}))]
                        if fault == 'missing':
                            rows.pop()
                        if fault == 'duplicate':
                            rows.append(rows[0])
                        if fault in ('failure', 'skipped'):
                            rows[0].update(conclusion=fault)
                        if fault == 'pending':
                            rows[0].update(status='queued', conclusion=None)
                        if fault == 'source':
                            rows[0].update(app=dict(id=1))
                        if fault == 'other':
                            rows[0].update(head_sha=new)
                        replies[query] = dict(total_count=len(rows), check_runs=rows)
                        parents = [dict(sha=old), dict(sha=head)]
                        paths = [dict(filename=repository.PATH, status='modified')]
                        if fault == 'single':
                            parents.pop()
                        if fault == 'intervening':
                            parents[0]['sha'] = 'c' * 40
                        if fault == 'unrelated':
                            parents[1]['sha'] = 'd' * 40
                        if fault == 'extra':
                            paths.append(dict(filename='other.yml', status='modified'))
                        if fault == 'outside':
                            paths[0]['filename'] = 'other.yml'
                        if fault == 'renamed':
                            paths[0]['status'] = 'renamed'
                        commit = dict(sha=new, parents=parents, files=paths)
                        if fault == 'no_files':
                            commit.pop('files')
                        if fault == 'limit':
                            commit['files'] = paths * 100
                        if fault == 'no_parent':
                            commit.pop('parents')
                        replies[base + '/commits/' + new + '?per_page=100'] = None if fault == 'unreadable' else commit
                        deployment = yaml.safe_load(files[new])
                        deployment['metadata'].update(uid='id', generation=2)
                        if fault == 'conflict':
                            deployment['spec']['replicas'] = 2
                        if fault == 'scaled_down':
                            deployment['spec']['replicas'] = 0
                        count = deployment['spec']['replicas']
                        live = dict(observedGeneration=2, updatedReplicas=count, availableReplicas=count)
                        if fault == 'surplus':
                            live['replicas'] = count + 1
                        if fault == 'zero':
                            live['availableReplicas'] = 0
                        if fault == 'updating':
                            live['updatedReplicas'] = 0
                        if fault == 'stale':
                            live['observedGeneration'] = 1
                        if fault == 'missing_generation':
                            deployment['metadata'].pop('generation')
                            live.pop('observedGeneration')
                        if fault != 'absent':
                            deployment['status'] = live
                        app = dict(status, health=dict(status='Progressing')) if fault == 'progressing' else status
                        resources.side_effect = [dict(status=app), deployment]
                        write.reset_mock()
                        result = repository.exercise(SETTINGS, state, phase)
                        self.assertIs(result[key], expected)
                        self.assertEqual(write.call_count, int(key == 'O04-01' and expected is True))
                        if key == 'O04-01':
                            self.assertIsNone(result['O04-02'])
                            self.assertEqual(expected is True, (state / 'confirmation-repository-change.json').exists())
            resources.side_effect = [dict(status={})]
            self.assertEqual({None}, set(repository.exercise(SETTINGS, state, phase).values()))
            receipt = state / 'confirmation-repository-change.json'
            saved = json.loads(receipt.read_text())
            for change, expected in [(dict(checks=[]), None), (dict(generation=0), None), (dict(revision=one), False), (dict(uid='different'), False)]:
                receipt.write_text(json.dumps(dict(saved, **change)))
                resources.side_effect = [dict(status=status), deployment]
                self.assertIs(repository.exercise(SETTINGS, state, phase)['O04-02'], expected)
            receipt.unlink()
            resources.side_effect = [dict(status=status), deployment]
            self.assertIsNone(repository.exercise(SETTINGS, state, phase)['O04-02'])
            self.assertTrue(all(len(c.args) == 1 and not c.kwargs for c in api.call_args_list))

    ##################################################################################################################################################
    # test_phase_guard_precedes_network_and_comments_remainメソッド
    # 作り直し後の変更を拒否し、既存注釈やコメントを保つ。
    ##################################################################################################################################################
    def test_phase_guard_precedes_network_and_comments_remain(self):
        with patch.object(repository, 'github_api') as api:
            with self.assertRaises(repository.SetupError):
                repository.exercise(SETTINGS, Path('.'), '画面とゲーム')
            api.assert_not_called()
        original = ORIGINAL.replace(b'metadata:\n', b'metadata:\n  # test-comment\n  annotations:\n    test-before: preserved\n')
        updated = repository.annotate(original, 'test-' + 'a' * 32)
        self.assertIn(b'# test-comment', updated)
        self.assertEqual(yaml.safe_load(updated)['metadata']['annotations']['test-before'], 'preserved')
        with self.assertRaises(repository.SetupError):
            repository.annotate(updated, 'test-' + 'b' * 32)


if __name__ == '__main__':
    unittest.main()
