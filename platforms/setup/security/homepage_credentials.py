######################################################################################################################################################
# ファイル   : homepage_credentials.py
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################

"""専用パスワードをハッシュにし、変更時だけsessionを無効にする。"""
from pathlib import Path
import sys
import base64
import hashlib
import hmac
import json
import re
import secrets

# 直接実行でもsetupの共通部品を読み込めるよう、基点をそろえる。
sys.path.insert(0, str(next(parent for parent in Path(__file__).resolve().parents if (parent / 'setup.sh').is_file() and (parent / 'site.yml').is_file())))


######################################################################################################################################################
# values 関数
# 同じパスワードの再実行では、saltとsession鍵を維持する。
######################################################################################################################################################
def values(password, existing=None):
    if not isinstance(password, str) or len(password) < 16 or len(password) > 1024:
        raise ValueError('applications.homepage.settings_passwordは16から1024文字で指定してください')
    existing = existing or {}
    encoded = existing.get('password-hash', '')
    match = re.fullmatch(r'scrypt\$([a-f0-9]{32})\$([a-f0-9]{128})', encoded)
    if match and re.fullmatch('[a-f0-9]{64}', existing.get('session-key', '')):
        candidate = hashlib.scrypt(password.encode(), salt=bytes.fromhex(match[1]), n=32768, r=8, p=1, maxmem=67108864, dklen=64)
        if hmac.compare_digest(candidate.hex(), match[2]):
            return dict(existing)
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, n=32768, r=8, p=1, maxmem=67108864, dklen=64)
    return {'password-hash': 'scrypt$' + salt.hex() + '$' + digest.hex(), 'session-key': secrets.token_hex(32)}


######################################################################################################################################################
# current 関数
# 存在しないSecretとAPIの失敗を区別し、既存の認証値だけを再利用する。
######################################################################################################################################################
def current(settings):
    from apps import kubectl
    result = kubectl('-n', 'homepage', 'get', 'secret', 'homepage-secret', '--ignore-not-found', '-o', 'json')
    data = json.loads(result.stdout).get('data', {}) if result.stdout.strip() else {}
    old = {key: base64.b64decode(value, validate=True).decode() for key, value in data.items()}
    if old and set(old) != {'password-hash', 'session-key'}:
        raise ValueError('homepage-secretの項目が予定と違います')
    return values(settings['applications']['homepage']['settings_password'], old)


if __name__ == '__main__':
    import sys
    try:
        from security.application_secrets import apply_values
        password = json.load(sys.stdin)['password']
        generated = current({'applications': {'homepage': {'settings_password': password}}})
        apply_values([('homepage', 'homepage-secret', generated)])
    except Exception:
        raise SystemExit('Homepageの認証設定の反映を停止しました') from None
