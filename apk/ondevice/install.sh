#!/usr/bin/env bash
# 把离线版装进已启动的模拟器/真机并拉起。
#   bash install.sh
#   TA_SERIAL=emulator-5554 bash install.sh
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HERE_M="$(cygpath -m "$HERE")"
BIN="$HERE_M/../bin"
APK="${TA_APK:-}"
PKG="com.ta.workbench"
ACT="$PKG/.MainActivity"
SERIAL="${TA_SERIAL:-127.0.0.1:16384}"

find_adb() {
  local c
  for c in "${TA_ADB:-}" \
           "/c/Program Files/Netease/MuMu/nx_device/12.0/shell/adb.exe" \
           "/c/Program Files/Netease/MuMu/nx_main/adb.exe"; do
    [ -n "$c" ] && [ -x "$c" ] && { cygpath -m "$c"; return 0; }
  done
  command -v adb >/dev/null 2>&1 && { command -v adb; return 0; }
  return 1
}

ADB="$(find_adb)" || { echo "找不到 adb：设置 TA_ADB 指向 adb.exe" >&2; exit 1; }

# 没指定就用设备 ABI 对得上的那个包
if [ -z "$APK" ]; then
  "$ADB" connect "$SERIAL" >/dev/null 2>&1 || true
  ABI="$("$ADB" -s "$SERIAL" shell getprop ro.product.cpu.abi 2>/dev/null | tr -d '\r')"
  case "$ABI" in
    arm64*) PICK="$BIN/ta-workbench-offline-arm64-v8a.apk" ;;
    x86_64*) PICK="$BIN/ta-workbench-offline-x86_64.apk" ;;
    *) PICK="" ;;
  esac
  [ -f "$PICK" ] || PICK="$(ls "$BIN"/ta-workbench-offline-*.apk 2>/dev/null | head -1)"
  APK="$PICK"
fi
[ -n "$APK" ] && [ -f "$APK" ] || { echo "找不到可装的包，先跑 bash build.sh" >&2; exit 1; }

echo "adb    : $ADB"
echo "serial : $SERIAL"
echo "apk    : $APK ($(du -h "$APK" | cut -f1))"

"$ADB" connect "$SERIAL" >/dev/null 2>&1 || true
state=""
for i in $(seq 1 10); do
  state="$("$ADB" -s "$SERIAL" get-state 2>/dev/null || true)"
  [ "$state" = "device" ] && break
  sleep 3
done
if [ "$state" != "device" ]; then
  alt="$("$ADB" devices | awk '$2=="device"{print $1; exit}')"
  if [ -n "$alt" ]; then
    echo "  $SERIAL 不可用，改用 $alt"
    SERIAL="$alt"; state="device"
  fi
fi
[ "$state" = "device" ] || { echo "设备未就绪（$SERIAL）" >&2; exit 1; }

echo "==> 安装"
# 和 WebView 版共用包名但签名可能不同，先卸再装更省心（数据会丢，仅首装需要）
"$ADB" -s "$SERIAL" install -r "$APK" || {
  echo "==> 覆盖失败（多半是签名不一致），卸载后重装"
  "$ADB" -s "$SERIAL" uninstall "$PKG" || true
  "$ADB" -s "$SERIAL" install "$APK"
}

echo "==> 启动"
"$ADB" -s "$SERIAL" shell am start -W -n "$ACT" | tail -3
echo
echo "看引擎日志： \"$ADB\" -s $SERIAL logcat -s python:D AndroidRuntime:E"
