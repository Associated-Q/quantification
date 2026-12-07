#!/usr/bin/env bash
# ============================================================================
#  技术分析工作台 · 离线版（手机本地跑 Python）打包脚本
#
#  和 apk/build.sh 的区别：那个是 WebView 外壳，必须连电脑的服务；
#  这个把 CPython 3.11（Chaquopy）、pandas/numpy、BM25 索引和行情库一起打进 APK，
#  启动时在手机本地起 FastAPI，断网也能查、能算（联网只影响行情抓取和 AI）。
#
#  为什么要搬出去构建：
#    1. 项目目录叫「技术分析」，AGP 直接拒绝非 ASCII 路径；
#    2. 项目目录里有删除守卫，pip/Gradle 一次清理几十个文件会被拦。
#  所以源码留在 apk/ondevice，构建在 C:/ta-build/ondevice 里做（可用 TA_BUILD_DIR 改）。
#  工具链在 C:/ta-toolchain（JDK17 + Gradle + Android SDK），可用 TA_TOOLCHAIN 改。
#
#  用法：
#     bash build.sh                     # x86_64 + arm64-v8a
#     TA_ABIS=x86_64 bash build.sh      # 只打模拟器能跑的那个
# ============================================================================
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HERE_M="$(cygpath -m "$HERE")"
TOOL="${TA_TOOLCHAIN:-C:/ta-toolchain}"
BUILD="${TA_BUILD_DIR:-C:/ta-build/ondevice}"
ABIS="${TA_ABIS:-x86_64,arm64-v8a}"

JDK="$TOOL/jdk-17.0.21+9"
GRADLE="$TOOL/gradle-8.11.1/bin/gradle"
SDK="$TOOL/sdk"
ABI_TAG="${ABIS//,/-}"
OUT="$HERE_M/../bin/ta-workbench-offline-$ABI_TAG.apk"

say() { printf '\n\033[36m==> %s\033[0m\n' "$*"; }
die() { printf '\n\033[31m[失败] %s\033[0m\n' "$*" >&2; exit 1; }

[ -x "$JDK/bin/java.exe" ] || die "缺 JDK 17：$JDK（AGP 8.5 不认 JDK 25）"
[ -f "$GRADLE" ] || die "缺 Gradle：$GRADLE"
[ -d "$SDK/platforms/android-34" ] || die "缺 Android SDK：$SDK"

find_python() {
  local c
  for c in "${TA_PYTHON:-}" \
           "/c/Users/AssociatedQuartz/.venvs/ta-gpu/Scripts/python.exe" \
           "$(command -v python 2>/dev/null || true)"; do
    [ -n "$c" ] || continue
    if [ -x "$c" ] || command -v "$c" >/dev/null 2>&1; then
      printf '%s\n' "$c"; return 0
    fi
  done
  return 1
}
PY="$(find_python)" || die "找不到 python"

export JAVA_HOME="$JDK"
export PATH="$JDK/bin:$PATH"
export ANDROID_HOME="$SDK"
export ANDROID_SDK_ROOT="$SDK"

# ---------------------------------------------------------------- 同步工程
say "同步工程到 $BUILD"
mkdir -p "$BUILD/app/src/main/java/com/ta/workbench" \
         "$BUILD/app/src/main/res" \
         "$BUILD/app/src/main/python"
cp "$HERE_M/settings.gradle" "$HERE_M/build.gradle" "$HERE_M/gradle.properties" "$BUILD/"
cp "$HERE_M/app/build.gradle" "$BUILD/app/build.gradle"
cp "$HERE_M/app/src/main/AndroidManifest.xml" "$BUILD/app/src/main/AndroidManifest.xml"
cp -r "$HERE_M/app/src/main/java/." "$BUILD/app/src/main/java/"
cp -r "$HERE_M/app/src/main/res/." "$BUILD/app/src/main/res/"
cp -r "$HERE_M/app/src/main/python/." "$BUILD/app/src/main/python/"
cp "$HERE_M/../.keystore/debug.jks" "$BUILD/app/keystore.jks"
printf 'sdk.dir=%s\n' "$SDK" > "$BUILD/local.properties"

# ------------------------------------------------------- 后端代码与数据
say "同步后端代码与数据"
"$PY" "$HERE_M/prepare_assets.py" --dest "$BUILD/app/src/main/python/server"

say "解包纯 Python 依赖到 _vendor"
"$PY" "$HERE_M/tools/vendor_py.py" --dest "$BUILD/app/src/main/python/server/_vendor"

# ------------------------------------------------------------------ 构建
say "Gradle 构建（ABI: $ABIS）"
"$GRADLE" -p "$BUILD" assembleRelease -PtaAbis="$ABIS" --no-daemon --console=plain

APK="$BUILD/app/build/outputs/apk/release/app-release.apk"
[ -f "$APK" ] || die "没找到产物，看上面的 Gradle 输出"
mkdir -p "$(dirname "$OUT")"
cp "$APK" "$OUT"

say "完成"
ls -lh "$OUT" | sed 's/^/  /'
printf '\n  装机： bash install.sh   （或 adb install -r "%s"）\n\n' "$OUT"
