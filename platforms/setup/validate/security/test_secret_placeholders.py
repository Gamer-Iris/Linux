######################################################################################################################################################
# ファイル   : test_secret_placeholders.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""パスワード類がGitHubに載らず、保護対象と通知対象が設定どおりであることを確認する。"""
from pathlib import Path
from unittest.mock import patch
import json
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

import yaml

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "platforms/setup"))
import inventory  # noqa: E402

PLACEHOLDER = "ご自分の環境に合わせてください。"
SECRETS = ROOT / "platforms/kubernetes/apps/secrets"
TASKS = (Path(__file__).resolve().parents[4] / 'platforms/setup/roles/control_plane/tasks/app_secrets.yml')
RULES = ROOT / "platforms/kubernetes/apps/monitoring/rules"


######################################################################################################################################################
# SecretPlaceholderTestsクラス
# 公開資材のSecretが全て未記入の雛形であることを確認する。
######################################################################################################################################################
class SecretPlaceholderTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_files_hold_placeholders_for_every_generated_keyメソッド
    # 生成する全Secretキーに雛形があり、暗号化済み実値を含まないことを確かめる。
    ##################################################################################################################################################
    def test_files_hold_placeholders_for_every_generated_key(self):
        generated = {}
        source = TASKS.read_text(encoding="utf-8")
        for name, body in re.findall(r'cat > "\$\{tmp_dir\}/([\w-]+\.yml)" <<\'EOF\'\n(.*?)\n      EOF', source, flags=re.S):
            generated[name] = set(re.findall(r"^        ([\w-]+):", body.split("stringData:")[1], flags=re.M))
        self.assertEqual(6, len(generated))
        from security.homepage_credentials import values
        generated['homepage-secret.yml'] = set(values('Synthetic-homepage-password-19'))
        self.assertEqual(7, len(generated))
        self.assertEqual(set(generated), {path.name for path in SECRETS.iterdir()})
        for name, keys in generated.items():
            values = yaml.safe_load((SECRETS / name).read_text(encoding="utf-8"))["spec"]["encryptedData"]
            self.assertEqual(keys, set(values), name)
            self.assertEqual({PLACEHOLDER}, set(values.values()), name)

    ##################################################################################################################################################
    # test_generated_values_never_reach_the_repositoryメソッド
    # 生成Secretの保存先とArgo CDの参照先が公開雛形の領域を使わないことを確かめる。
    ##################################################################################################################################################
    def test_generated_values_never_reach_the_repository(self):
        self.assertNotIn("kubernetes/apps/secrets", TASKS.read_text(encoding="utf-8"))
        for path in (ROOT / "platforms/kubernetes").glob("argo-cd-apps-*.yml"):
            self.assertNotIn("apps/secrets", path.read_text(encoding="utf-8"), path.name)

    ##################################################################################################################################################
    # test_check_rejects_an_encrypted_valueメソッド
    # 雛形の案内文は許し、架空の暗号化値に差し替えると秘密検査が不合格になる。
    ##################################################################################################################################################
    def test_check_rejects_an_encrypted_value(self):
        script = (Path(__file__).resolve().parents[4] / 'platforms/setup/validate/check_secrets.sh')
        text = ((Path(__file__).resolve().parents[4] / 'platforms/kubernetes/apps/secrets/cloudflare-secret.yml')).read_text(encoding="utf-8")
        for value, expected in ((PLACEHOLDER, 0), ("AgSyntheticCiphertext", 1)):
            with self.subTest(value=value), tempfile.TemporaryDirectory(dir=ROOT) as tmp:
                (Path(tmp) / "cloudflare-secret.yml").write_text(text.replace(PLACEHOLDER, value), encoding="utf-8", newline="\n")
                result = subprocess.run([shutil.which("bash"), script.relative_to(ROOT).as_posix(), Path(tmp).name], cwd=ROOT, capture_output=True)
                self.assertEqual(expected, result.returncode, result.stdout.decode("utf-8", "replace"))


######################################################################################################################################################
# ProtectedHostTestsクラス
# inventoryと各playで保護hostを操作対象から除くことを確認する。
######################################################################################################################################################
class ProtectedHostTests(unittest.TestCase):
    ##################################################################################################################################################
    # buildメソッド
    # 模擬yqに指定設定を渡し、実際のinventory生成を実行する。
    ##################################################################################################################################################
    def build(self, nodes, safety):
        data = {"username": "u", "password": "p", "key": "k", "nodes": nodes, **safety}

        ##############################################################################################################################################
        # lookup 関数
        # 試験設定の入れ子をyq形式のパスで参照する。
        ##############################################################################################################################################
        def lookup(path, _):
            value = data
            for part in path.strip(".").split("."):
                value = value.get(part) if isinstance(value, dict) else None
            return value

        with patch.object(inventory, "yq_eval", side_effect=lookup), patch.object(inventory, "yq_eval_json", side_effect=lookup):
            return inventory.build_inventory("synthetic")

    ##################################################################################################################################################
    # test_protected_hosts_are_refused_in_every_groupメソッド
    # 全nodeグループで保護IP・保護名を拒否し、非保護nodeは受け入れる。
    ##################################################################################################################################################
    def test_protected_hosts_are_refused_in_every_group(self):
        safety = {"safety": {"protected_hosts": [{"name": "keep", "ip": "192.0.2.9"}]}}
        for group in ("control_plane", "workers", "proxmox"):
            for node in ({"ip": "192.0.2.9"}, {"ip": "192.0.2.1", "name": "keep"}):
                with self.subTest(group=group, node=node), self.assertRaisesRegex(ValueError, "Protected target refused"):
                    self.build({group: [node]}, safety)
            self.build({group: [{"ip": "192.0.2.1"}]}, safety)

    ##################################################################################################################################################
    # test_untouched_template_still_builds_an_inventoryメソッド
    # 雛形の構造を使ってinventoryを生成できることを確かめる。
    ##################################################################################################################################################
    def test_untouched_template_still_builds_an_inventory(self):
        template = yaml.safe_load(((Path(__file__).resolve().parents[4] / 'platforms/settings/settings_secret_template.yml')).read_text(encoding="utf-8"))
        result = self.build(template["nodes"], {"safety": template["safety"]})
        self.assertEqual(1, len(result["control_plane"]["hosts"]))

    ##################################################################################################################################################
    # test_missing_protection_setting_stopsメソッド
    # 保護対象の設定欠落を止め、明示した空一覧とは区別する。
    ##################################################################################################################################################
    def test_missing_protection_setting_stops(self):
        with self.assertRaisesRegex(ValueError, "protected_hosts"):
            self.build({"workers": [{"ip": "192.0.2.1"}]}, {})
        self.build({"workers": [{"ip": "192.0.2.1"}]}, {"safety": {"protected_hosts": []}})

    ##################################################################################################################################################
    # test_every_play_checks_the_target_firstメソッド
    # 全playが最初に構築対象と保護対象を照合することを確かめる。
    ##################################################################################################################################################
    def test_every_play_checks_the_target_first(self):
        plays = yaml.safe_load(((Path(__file__).resolve().parents[4] / 'platforms/setup/site.yml')).read_text(encoding="utf-8"))
        for play in plays:
            self.assertTrue(play.get("vars_files"), play["name"])
            conditions = play["pre_tasks"][0]["ansible.builtin.assert"]["that"]
            self.assertTrue(any("nodes.control_plane + nodes.workers" in item for item in conditions), play["name"])
            self.assertTrue(any("safety.protected_hosts" in item for item in conditions), play["name"])

    ##################################################################################################################################################
    # test_proxmox_only_receives_common_settingsメソッド
    # 物理hostを含むplayを共通導入・node設定だけに限定する。
    ##################################################################################################################################################
    def test_proxmox_only_receives_common_settings(self):
        plays = yaml.safe_load(((Path(__file__).resolve().parents[4] / 'platforms/setup/site.yml')).read_text(encoding="utf-8"))
        allowed = [
            play["name"] for play in plays
            if any("nodes.proxmox" in item for item in play["pre_tasks"][0]["ansible.builtin.assert"]["that"])
        ]
        self.assertEqual(["all"] * 2, [play["hosts"] for play in plays if play["name"] in allowed])
        self.assertEqual(["Play 1", "Play 7"], [name.split(":")[0] for name in allowed])

    ##################################################################################################################################################
    # test_update_package_strategy_avoids_removalメソッド
    # 更新でパッケージを自動削除せず、Proxmox用の更新方法を選ぶ。
    ##################################################################################################################################################
    def test_update_package_strategy_avoids_removal(self):
        import sys
        sys.path.insert(0, str(ROOT / 'platforms/setup'))
        from maintenance.update_operations import package_script
        update = package_script('20270102T000000Z-12345678')
        self.assertIn('if command -v pveversion', update)
        self.assertIn('--no-remove dist-upgrade', update)
        self.assertIn('--with-new-pkgs --no-remove upgrade', update)
        self.assertNotIn('autoremove', update)


######################################################################################################################################################
# DiscordRoutingTestsクラス
# 選んだ警告の通知先と再通知間隔を確認する。
######################################################################################################################################################
class DiscordRoutingTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_selected_warnings_exist_and_use_the_same_webhookメソッド
    # 定義済み警告だけを共通Webhookへ送り、任意機能の原本コピーも一致する。
    ##################################################################################################################################################
    def test_selected_warnings_exist_and_use_the_same_webhook(self):
        path = (Path(__file__).resolve().parents[4] / 'platforms/kubernetes/apps/monitoring/rules/discord-alertmanager-config.yml')
        critical, warning = yaml.safe_load_all(path.read_text(encoding="utf-8"))
        selected = next(m["value"] for m in warning["spec"]["route"]["matchers"] if m["name"] == "alertname").split("|")
        defined = set()
        for rules in RULES.glob("*-alerts.yml"):
            for group in yaml.safe_load(rules.read_text(encoding="utf-8"))["spec"]["groups"]:
                defined |= {rule["alert"] for rule in group["rules"] if rule["labels"]["severity"] == "warning"}
        self.assertEqual(defined, set(selected))
        self.assertEqual("24h", warning["spec"]["route"]["repeatInterval"])
        self.assertEqual(critical["spec"]["receivers"][0]["discordConfigs"], warning["spec"]["receivers"][0]["discordConfigs"])
        baseline = json.loads(((Path(__file__).resolve().parents[4] / 'platforms/setup/maintenance/optional-baseline.json')).read_text(encoding="utf-8"))
        self.assertEqual(path.read_text(encoding="utf-8"), baseline[path.relative_to(ROOT).as_posix()])


if __name__ == "__main__":
    unittest.main()
