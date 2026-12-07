#!/usr/bin/env bash
# 把 bin/ta-workbench.apk 装进已启动的模拟器（或真机）并拉起。
#
#   bash install.sh                # 默认 MuMu，127.0.0.1:16384
#   TA_SERIAL=127.0.0.1:16416 bash install.sh   # 多开时的第二个实例
#   TA_SERIAL=emulator-5554 bash install.sh
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HERE_M="$(cygpath -m "$HERE")"
APK="$HERE_M/bin/ta-workbench.apk"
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
[ -f "$APK" ] || { echo "找不到 $APK，先跑 bash build.sh" >&2; exit 1; }

echo "adb    : $ADB"
echo "serial : $SERIAL"

"$ADB" connect "$SERIAL" >/dev/null 2>&1 || true
state=""
for i in 1 2 3 4 5 6 7 8 9 10; do
  state="$("$ADB" -s "$SERIAL" get-state 2>/dev/null || true)"
  [ "$state" = "device" ] && break
  sleep 3
done

# MuMu 有时把实例挂在 emulator-5554 而不是 16384，这里兜底挑一个可用设备
if [ "$state" != "device" ]; then
  alt="$("$ADB" devices | awk '$2=="device"{print $1; exit}')"
  if [ -n "$alt" ]; then
    echo "  $SERIAL 不可用，改用 $alt"
    SERIAL="$alt"
    state="device"
  fi
fi
[ "$state" = "device" ] || { echo "设备未就绪（$SERIAL）。先启动模拟器，或改 TA_SERIAL。" >&2; exit 1; }

echo "==> 安装"
"$ADB" -s "$SERIAL" install -r -g "$APK"

echo "==> 启动"
"$ADB" -s "$SERIAL" shell am start -W -n "$ACT" | tail -3

echo
echo "完成。截图： \"$ADB\" -s $SERIAL exec-out screencap -p > shot.png"
echo "日志：   \"$ADB\" -s $SERIAL logcat -s WebView:I chromium:I"
