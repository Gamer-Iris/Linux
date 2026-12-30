######################################################################################################################################################
# ファイル   : test_control_plane_security.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import base64
import copy
import hashlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from security import control_plane_security as security
from backup import encryption_backup as backup
from security.ssh_keys import SetupError

ROOT = Path(__file__).resolve().parents[4]


######################################################################################################################################################
# ControlSecurityTestsクラス
# 暗号化、復号検査、監査の条件を外した場合に失敗することを確かめる。
######################################################################################################################################################
class ControlSecurityTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_key_generation_is_initial_onlyメソッド
    # 初回に鍵を作り、再実行で交換せず、構築済みの紛失や別ホストでは止まる。
    ##################################################################################################################################################
    def test_key_generation_is_initial_only(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(security.socket, 'gethostname', return_value='ubuntu-101'):
            folder = Path(directory) / 'linux-security'
            security.prepare(folder)
            key = (folder / 'encryption.json').read_bytes()
            # WindowsではPOSIXの所有者とmodeを再現できないため、値を模擬する。
            original = Path.stat

            ##########################################################################################################################################
            # stat 関数
            # 鍵以外のパス判定は実際の一時フォルダに委ねる。
            ##########################################################################################################################################
            def stat(path, *args, **kwargs):
                value = original(path, *args, **kwargs)
                if path == folder / 'encryption.json' and kwargs.get('follow_symlinks', True):
                    return Mock(st_uid=0, st_mode=0o100600)
                return value

            with patch.object(Path, 'stat', stat), patch.object(security.os, 'getuid', return_value=0, create=True):
                security.prepare(folder)
            self.assertEqual(key, (folder / 'encryption.json').read_bytes())
            (folder / 'encryption.json').unlink()
            (folder.parent / 'admin.conf').touch()
            with self.assertRaises(AssertionError):
                security.prepare(folder)
            with patch.object(security.socket, 'gethostname', return_value='ubuntu-201'), self.assertRaises(AssertionError):
                security.prepare(folder)

    ##################################################################################################################################################
    # test_plaintext_fallback_and_bad_keys_are_rejectedメソッド
    # 平文fallback、対象抜け、短い鍵を別々に拒否する。
    ##################################################################################################################################################
    def test_plaintext_fallback_and_bad_keys_are_rejected(self):
        value = {
            'apiVersion': 'apiserver.config.k8s.io/v1', 'kind': 'EncryptionConfiguration', 'resources': [
                {'resources': ['secrets'], 'providers': [{'aescbc': {'keys': [{'name': 'initial', 'secret': base64.b64encode(b'k' * 32).decode()}]}}]}
            ]
        }
        security.validate(value)
        broken = copy.deepcopy(value)
        broken['resources'][0]['providers'].insert(0, {'identity': {}})
        with self.assertRaises(AssertionError):
            security.validate(broken)
        broken = copy.deepcopy(value)
        broken['resources'][0]['resources'] = ['configmaps']
        with self.assertRaises(AssertionError):
            security.validate(broken)
        broken = copy.deepcopy(value)
        broken['resources'][0]['providers'][0]['aescbc']['keys'][0]['secret'] = base64.b64encode(b'short').decode()
        with self.assertRaises(AssertionError):
            security.validate(broken)

    ##################################################################################################################################################
    # test_restore_requires_decryption_and_matching_contentメソッド
    # 復元APIが復号できない場合や異なる値を返した場合に合格を残さない。
    ##################################################################################################################################################
    def test_restore_requires_decryption_and_matching_content(self):
        raw = b'test-canary'
        record = {'check_sha256': hashlib.sha256(raw).hexdigest(), 'image': 'registry.k8s.io/kube-apiserver@sha256:' + 'a' * 64}
        result = Mock(returncode=0, stdout=json.dumps({'data': {'check': base64.b64encode(raw).decode()}}).encode())
        with patch.object(backup, 'kubectl', return_value=result), patch.object(backup.time, 'sleep'):
            backup.verify('linux-restore-fixture', 'etcd-check', record)
            record['check_sha256'] = '0' * 64
            with self.assertRaises(SetupError):
                backup.verify('linux-restore-fixture', 'etcd-check', record)
            result.returncode = 1
            with self.assertRaises(SetupError):
                backup.verify('linux-restore-fixture', 'etcd-check', record)
        args = backup.containers(record)[0]['command']
        self.assertIn('--bind-address=127.0.0.1', args)
        self.assertIn('--etcd-servers=http://127.0.0.1:2379', args)
        self.assertIn('--encryption-provider-config=/volume/encryption.json', args)

    ##################################################################################################################################################
    # test_initial_template_and_metadata_only_auditメソッド
    # API起動への設定漏れと、本文やexec引数の監査への混入を検出する。
    ##################################################################################################################################################
    def test_initial_template_and_metadata_only_audit(self):
        text = ((Path(__file__).resolve().parents[4] / 'platforms/setup/roles/control_plane/templates/kubeadm_config.yaml.j2')).read_text(encoding='utf-8')
        for required in ('encryption-provider-config', 'audit-policy-file', 'audit-log-path', 'readOnly: true'):
            self.assertIn(required, text)
        with tempfile.TemporaryDirectory() as directory, patch.object(security.socket, 'gethostname', return_value='ubuntu-101'):
            folder = Path(directory) / 'security'
            security.prepare(folder)
            audit = json.loads((folder / 'audit.json').read_text())
            self.assertEqual(audit['rules'][-1], {'level': 'Metadata'})
            self.assertEqual({rule['level'] for rule in audit['rules']}, {'None', 'Metadata'})
            self.assertIn('pods/exec', audit['rules'][0]['resources'][0]['resources'])


if __name__ == '__main__':
    unittest.main()
