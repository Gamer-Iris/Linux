######################################################################################################################################################
# ファイル   : test_physical_inventory.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

import copy
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from bootstrap.physical_inventory import validate_inventory
from security.ssh_keys import SetupError


######################################################################################################################################################
# InventoryTestsクラス
# 読み取り結果の機器・ディスク・容量・既存環境の不一致を検出する。
######################################################################################################################################################
class InventoryTests(unittest.TestCase):
    ##################################################################################################################################################
    # test_identity_usage_capacity_and_existing_guestsメソッド
    # 正常な3台だけを受け付け、対象違いと既存データを拒否する。
    ##################################################################################################################################################
    def test_identity_usage_capacity_and_existing_guests(self):
        config = {'nodes': [{'name': f'pve-0{index}', 'osd_disk': '/dev/disk/by-id/test', 'osd_serial': 'TEST'} for index in range(1, 4)]}
        records = [
            {
                'name': f'pve-0{index}', 'machine_id': str(index), 'cluster': False, 'vms': [],
                'root_free': 10 * 1024 ** 3, 'devices': {'test': '/dev/sdb'},
                'disks': {'blockdevices': [{'path': '/dev/sdb', 'serial': 'TEST', 'type': 'disk', 'ro': False, 'size': 100 * 1024 ** 3, 'mountpoints': [None]}]}
            } for index in range(1, 4)
        ]
        self.assertEqual(3, len(validate_inventory(records, config)))
        for field, value in (('name', 'pve-04'), ('machine_id', '2'), ('cluster', True), ('vms', [{'vmid': 401}]), ('root_free', 0)):
            broken = copy.deepcopy(records)
            broken[0][field] = value
            with self.subTest(field=field), self.assertRaises(SetupError):
                validate_inventory(broken, config)
        for field, value in (('serial', 'OTHER'), ('ro', True), ('children', [{}]), ('mountpoints', ['/']), ('type', 'part')):
            broken = copy.deepcopy(records)
            broken[0]['disks']['blockdevices'][0][field] = value
            with self.subTest(field=field), self.assertRaises(SetupError):
                validate_inventory(broken, config)


if __name__ == '__main__':
    unittest.main()
