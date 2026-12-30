######################################################################################################################################################
# ファイル   : test_bedrock_address.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import contextlib
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import MagicMock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[3]))
from game.minecraft import bedrock_address as bedrock
from game.minecraft import minecraft_initial as minecraft
from security.ssh_keys import SetupError
from validate.crosscutting.test_validate_settings import valid_settings


######################################################################################################################################################
# BedrockAddressTestsクラス
# 接続候補の検証と、再起動失敗時に保守状態を残す動作を確認する。
######################################################################################################################################################
class BedrockAddressTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_lookup_gapメソッド
    # 取得失敗が続いた場合だけ通知し、同じIPの確認でも解消する。
    ##################################################################################################################################################
    def test_lookup_gap(self):
        from security.security_health import local_issues
        settings = self.settings()
        settings.pop('nodes', None)
        settings['applications']['minecraft']['public_ipv4'] = 'auto'
        with tempfile.TemporaryDirectory() as temp, patch('time.time', return_value=100000) as clock, patch.object(bedrock, 'addresses') as query:
            state = Path(temp)
            (state / 'minecraft').mkdir()
            (state / 'minecraft/complete').touch()
            (state / 'bedrock-address.json').write_text('["same"]')
            self.assertNotIn('bedrock-ipv4', local_issues(settings, state, 100000))
            query.side_effect = OSError('offline')
            for at in (100000, 103599, 103600):
                clock.return_value = at
                with self.assertRaises(OSError):
                    bedrock.refresh(settings, state)
                if at < 103600:
                    self.assertNotIn('bedrock-ipv4', local_issues(settings, state, 103600))
            self.assertIn('bedrock-ipv4', local_issues(settings, state, 103600))
            query.side_effect = None
            query.return_value = ['same']
            bedrock.refresh(settings, state)
            self.assertNotIn('bedrock-ipv4', local_issues(settings, state, 120000))
            self.assertEqual(json.loads((state / 'bedrock-address-scheduled.json').read_text())['at'], 103600)

    ##################################################################################################################################################
    # settingsメソッド
    # 試験用の設定にMinecraftのLAN側アドレスを設定する。
    ##################################################################################################################################################
    def settings(self):
        settings = valid_settings()
        settings['network']['service_ips']['minecraft_proxy'] = '192.168.11.77'
        return settings

    ##################################################################################################################################################
    # test_auto_uses_ipv4_endpoint_and_rejects_private_missing_or_duplicateメソッド
    # IPv4用の取得先を使い、私用IP・IP欠落・重複応答を拒否することを確かめる。
    ##################################################################################################################################################
    def test_auto_uses_ipv4_endpoint_and_rejects_private_missing_or_duplicate(self):
        for body, good in [(b'ip=8.8.4.4\n', True), (b'ip=192.168.1.1\n', False), (b'ip=8.8.4.4\nip=1.1.1.1\n', False), (b'colo=NRT\n', False)]:
            response = MagicMock()
            response.__enter__.return_value.status = 200
            response.__enter__.return_value.read.return_value = body
            opener = MagicMock()
            opener.open.return_value = response
            with patch.object(bedrock.urllib.request, 'build_opener', return_value=opener):
                if good:
                    self.assertEqual(['192.168.11.77:19132', '8.8.4.4:19132'], bedrock.addresses(self.settings()))
                else:
                    with self.assertRaises(SetupError):
                        bedrock.addresses(self.settings())
            self.assertEqual('https://1.1.1.1/cdn-cgi/trace', opener.open.call_args.args[0].full_url)

    ##################################################################################################################################################
    # test_explicit_candidates_disable_stun_and_share_tcp_udp_portメソッド
    # 指定候補を使うときのSTUN無効化とTCP・UDPポートの一致を確認する。
    ##################################################################################################################################################
    def test_explicit_candidates_disable_stun_and_share_tcp_udp_port(self):
        candidates = ['192.168.11.77:19132', '8.8.4.4:19132']
        value = {'java': {}, 'bedrock': {}, 'config-version': 6}

        ##############################################################################################################################################
        # update 関数
        # 更新対象の設定パスを検査し、メモリ上の値にだけ変更を適用する。
        ##############################################################################################################################################
        def update(path, modify):
            self.assertEqual(bedrock.CONFIG, path)
            modify(value)
        with patch.object(minecraft, 'update_yaml', side_effect=update), patch.object(bedrock, 'private_write'):
            bedrock.configure(self.settings(), candidates)
        self.assertEqual(candidates, value['bedrock']['signaling']['advertise-addresses'])
        self.assertFalse(value['bedrock']['signaling']['stun-discovery'])
        self.assertEqual(19132, value['bedrock']['webrtc-port'])
        self.assertEqual(19132, value['bedrock']['port'])

    ##################################################################################################################################################
    # test_unchanged_address_does_not_stop_or_writeメソッド
    # 接続候補が変わらなければサーバー停止も設定書き込みもしないことを確かめる。
    ##################################################################################################################################################
    def test_unchanged_address_does_not_stop_or_write(self):
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp)
            (state / 'minecraft').mkdir()
            (state / 'minecraft/complete').touch()
            candidates = ['192.168.11.77:19132', '8.8.4.4:19132']
            (state / 'bedrock-address.json').write_text(json.dumps(candidates))
            with patch.object(bedrock, 'addresses', return_value=candidates), patch.object(minecraft, 'stop') as stop, patch.object(bedrock, 'configure') as configure:
                bedrock.refresh(self.settings(), state)
            stop.assert_not_called()
            configure.assert_not_called()

    ##################################################################################################################################################
    # test_failed_restart_preserves_pending_and_does_not_release_lockメソッド
    # 起動失敗時は再停止し、再開記録と保守ロックを残すことを確かめる。
    ##################################################################################################################################################
    def test_failed_restart_preserves_pending_and_does_not_release_lock(self):
        with tempfile.TemporaryDirectory() as temp, contextlib.ExitStack() as stack:
            state = Path(temp)
            (state / 'minecraft').mkdir()
            (state / 'minecraft/complete').touch()
            stack.enter_context(patch.object(bedrock, 'addresses', return_value=['fixture']))
            stack.enter_context(patch.object(bedrock, 'configure'))
            for name in ('verify_volumes', 'maintenance_pod', 'patch_resource'):
                stack.enter_context(patch.object(minecraft, name))
            stack.enter_context(patch.object(minecraft, 'acquire', return_value={'crons': {}, 'automated': {}}))
            stack.enter_context(patch.object(minecraft, 'read_file', return_value=b'synthetic-config'))
            stack.enter_context(patch.object(minecraft, 'start', side_effect=SetupError('fixture')))
            stop = stack.enter_context(patch.object(minecraft, 'stop'))
            command = stack.enter_context(patch.object(minecraft, 'kubectl'))
            with self.assertRaises(SetupError):
                bedrock.refresh(self.settings(), state)
            self.assertEqual(2, stop.call_count)
            command.assert_not_called()
            self.assertTrue((state / 'bedrock-refresh/pending.json').exists())


if __name__ == '__main__':
    unittest.main()
