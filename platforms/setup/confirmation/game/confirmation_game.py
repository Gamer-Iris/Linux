######################################################################################################################################################
# ファイル   : confirmation_game.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""本番の版を守り、認証なしの接続先を隔離環境に限定する。"""
import json
from pathlib import Path
import re

from core.browser_runtime import run_browser
from security.ssh_keys import SetupError

ROOT = Path(__file__).resolve().parents[4]




HERE = Path(__file__).resolve().parents[1]
LOCK = (ROOT / 'platforms/kubernetes/apps/minecraft/settings/minecraft-jars.lock.json')


######################################################################################################################################################
# versions 関数
# 本番のPaperと接続プログラムの対応が一致しなければ止める。
######################################################################################################################################################
def versions():
    actual = json.loads(LOCK.read_text(encoding='utf-8'))
    if actual['paper']['version'] != '26.3' or actual['paper']['build'] != 278:
        raise SetupError('確認したPaperの版と資材が一致しません')
    return actual


######################################################################################################################################################
# client_lock 関数
# 依存物を含む検証値と修正済みの配布物が揃うまで起動しない。
######################################################################################################################################################
def client_lock():
    lock = json.loads((ROOT / 'platforms/setup/confirmation/game/confirmation-game-lock.json').read_text(encoding='utf-8'))
    java = lock['java']
    if lock.get('verified') is not True or not java.get('scope_verified'):
        raise SetupError('接続プログラムの公式配布物の照合が未完了です')
    if java['minecraft'] != versions()['paper']['version'] or java['protocol'] != 777:
        raise SetupError('Javaの接続版が本番と違います')
    if java['version'].endswith('SNAPSHOT') or not java.get('dependencies'):
        raise SetupError('Javaの依存物を全て固定してください')
    for item in java['dependencies']:
        if not re.fullmatch('[a-f0-9]{64}', item.get('sha256', '')) or not item.get('version') or not item['url'].startswith('https://'):
            raise SetupError('Javaの依存物の検証値がありません')
    for name in ('java_image', 'bedrock_image'):
        if not re.fullmatch(r'[^\s]+@sha256:[a-f0-9]{64}', lock.get(name, '')):
            raise SetupError('接続用imageのdigestがありません')
    packages = json.loads((ROOT / 'platforms/setup/confirmation/game/clients/package-lock.json').read_text())['packages']
    if not packages or any(not item.get('integrity', '').startswith('sha512-') for name, item in packages.items() if name):
        raise SetupError('統合版の依存物の検証値がありません')
    return lock


######################################################################################################################################################
# production 関数
# 本番の認証を変更せず、固定版の応答を確認する。
######################################################################################################################################################
def production(settings):
    versions()
    answer = run_browser(
        (ROOT / 'platforms/setup/confirmation/game/confirmation_game_status.py').read_text(encoding='utf-8'),
        {'host': settings['network']['service_ips']['minecraft_proxy'], 'protocol': 777, 'bedrock': '1.26.70', 'transport': 'nethernet'},
        journal=Path.home() / '.local/state/linux-setup/confirmation-resources.json'
    )
    result = answer['checks']
    if result.get('M02-04') is True:
        from confirmation.game.confirmation_java import negative
        try:
            result.update(negative(settings, Path.home() / '.local/state/linux-setup'))
        except Exception:
            result['M05-04'] = False
    if result.get('M03-04') is True:
        from confirmation.game.confirmation_node import run
        try:
            result.update(run({'host': settings['network']['service_ips']['minecraft_proxy']}, Path.home() / '.local/state/linux-setup'))
        except Exception:
            result['M05-05'] = False
    return result
