#!/bin/bash
######################################################################################################################################################
# ファイル   : cifs_support.sh
#
# ----------------------------------------------------------------------------------------------------------------------------------------------------
# 【修正履歴】
# V-001      : 2027/01/09                 Gamer-Iris   新規作成
#
######################################################################################################################################################
set -euo pipefail
case "$(hostname -s)" in ubuntu-101|ubuntu-201|ubuntu-301) ;; *) exit 41;; esac
. /etc/os-release
[ "$ID" = ubuntu ] && [ "$VERSION_ID" = 24.04 ]
kernel=$(uname -r)
[[ "$kernel" =~ ^[0-9][A-Za-z0-9.+-]*-generic$ ]]
case "${1:-}" in
  install|check) ;;
  *) exit 42;;
esac
apt_ready=false

######################################################################################################################################################
# install_missing 関数
# install指定の場合だけ不足パッケージを補い、同じ実行中のapt updateは1回にまとめる。
# @param  $@ : $1 installまたはcheck。$2以降 導入するパッケージ。
# @return check指定は1。installはaptの終了結果。
######################################################################################################################################################
install_missing() {
  [ "$1" = install ] || return 1
  shift
  export DEBIAN_FRONTEND=noninteractive
  if [ "$apt_ready" = false ]; then
    apt-get -o DPkg::Lock::Timeout=300 update -q
    apt_ready=true
  fi
  apt-get -o DPkg::Lock::Timeout=300 --no-remove install -y -q "$@"
}
for package in cifs-utils kmod linux-image-extra-virtual; do
  if [ "$(dpkg-query -W -f='${Status}' "$package" 2>/dev/null)" != 'install ok installed' ]; then
    install_missing "$1" "$package"
    [ "$(dpkg-query -W -f='${Status}' "$package")" = 'install ok installed' ]
  fi
done
command -v modinfo >/dev/null
command -v modprobe >/dev/null
command -v mount.cifs >/dev/null

######################################################################################################################################################
# ensure_modules 関数
# 指定kernelにCIFSとUTF-8のモジュールがあるか調べ、install時だけ不足分を補う。
# @param  $1 : kernel版
# @param  $2 : installまたはcheck
# @return 両モジュールの存在を確認できれば0、未確認なら失敗。
######################################################################################################################################################
ensure_modules() {
  local version=$1 mode=$2
  [[ "$version" =~ ^[0-9][A-Za-z0-9.+-]*-generic$ ]]
  if ! modinfo -k "$version" cifs >/dev/null 2>&1 || ! modinfo -k "$version" nls_utf8 >/dev/null 2>&1; then
    install_missing "$mode" "linux-modules-extra-$version"
  fi
  modinfo -k "$version" cifs >/dev/null
  modinfo -k "$version" nls_utf8 >/dev/null
}
ensure_modules "$kernel" "$1"
# 再起動後のカーネルも含めて、導入済みの起動イメージを全て確認する。
for image in /boot/vmlinuz-*; do
  [ -f "$image" ] || continue
  version=${image##*/vmlinuz-}
  ensure_modules "$version" "$1"
done
modprobe cifs
modprobe nls_utf8
grep -qw cifs /proc/filesystems
