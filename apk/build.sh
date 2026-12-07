#!/usr/bin/env bash
# ============================================================================
#  技术分析工作台 · 安卓客户端打包脚本
#
#  不依赖 Gradle / Android Studio，只用 aapt2 + javac + d8 + zipalign + apksigner。
#  第一次运行会自动下载 Android cmdline-tools 与 platform/build-tools（约 250 MB）。
#
#  用法：
#     bash build.sh               # 增量构建
#     bash build.sh --clean       # 先清 build/ 再构建
#     bash build.sh --clean-all   # 连工具链一起清掉（下次重新下载）
#
#  产物：bin/ta-workbench.apk
# ============================================================================
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
HERE_M="$(cygpath -m "$HERE")"

# 工具链默认放在 ASCII 路径下（Gradle/AGP 对中文路径和项目目录里的批量删除都不友好）
TOOL="${TA_TOOLCHAIN:-C:/ta-toolchain}"
[ -d "$TOOL/sdk" ] || TOOL="$HERE_M/.toolchain"
SDK="${TA_ANDROID_SDK:-$TOOL/sdk}"
KEYSTORE="${TA_KEYSTORE:-$HERE_M/.keystore/debug.jks}"

COMPILE_SDK=34
BUILD_TOOLS=35.0.0
MIN_SDK=24
VERSION_CODE=1
VERSION_NAME="1.0.0"
APK_NAME="ta-workbench.apk"
PKG="com.ta.workbench"

CMDLINE_TOOLS_URL="https://dl.google.com/android/repository/commandlinetools-win-11076708_latest.zip"

ANDROID_JAR="$SDK/platforms/android-$COMPILE_SDK/android.jar"
AAPT2="$SDK/build-tools/$BUILD_TOOLS/aapt2.exe"
ZIPALIGN="$SDK/build-tools/$BUILD_TOOLS/zipalign.exe"
D8_JAR="$SDK/build-tools/$BUILD_TOOLS/lib/d8.jar"
APKSIGNER_JAR="$SDK/build-tools/$BUILD_TOOLS/lib/apksigner.jar"

say() { printf '\n\033[36m==> %s\033[0m\n' "$*"; }
die() { printf '\n\033[31m[失败] %s\033[0m\n' "$*" >&2; exit 1; }

# aapt2 是窄字符程序，路径里有中文（本项目目录叫「技术分析」）会解析失败。
# 所以凡是交给它的路径都先转成相对 apk/ 的形式：相对路径里没有中文。
rel() {
  case "$1" in
    "$HERE_M"/*) printf '%s' "${1#"$HERE_M"/}" ;;
    *) printf '%s' "$1" ;;
  esac
}

# 刚解压的大目录常被杀软/索引器短暂占用，mv 会报 Permission denied，这里重试并回退到复制
move_dir() {
  local src="$1" dst="$2" i
  for i in 1 2 3 4 5; do
    if mv "$src" "$dst" 2>/dev/null; then return 0; fi
    sleep 1
  done
  cp -r "$src" "$dst" && rm -rf "$src"
}

# ----------------------------------------------------------------- 环境检查
find_java() {
  local c
  for c in "${TA_JAVA_HOME:-}" \
           "/c/Program Files/Java/jdk-25" \
           "/c/Program Files/Java/jdk-21" \
           "/c/Program Files/Java/jdk-17" \
           "/c/Program Files/Android/Android Studio/jbr"; do
    [ -n "$c" ] || continue
    if [ -x "$c/bin/java.exe" ] || [ -x "$c/bin/java" ]; then
      cygpath -m "$c"
      return 0
    fi
  done
  if command -v javac >/dev/null 2>&1; then
    dirname "$(dirname "$(command -v javac)")"
    return 0
  fi
  return 1
}

find_python() {
  local c
  for c in "${TA_PYTHON:-}" \
           "/c/Users/AssociatedQuartz/.venvs/ta-gpu/Scripts/python.exe" \
           "$(command -v python 2>/dev/null || true)" \
           "$(command -v python3 2>/dev/null || true)"; do
    [ -n "$c" ] || continue
    if [ -x "$c" ] || command -v "$c" >/dev/null 2>&1; then
      printf '%s\n' "$c"
      return 0
    fi
  done
  return 1
}

JAVA="$(find_java)" || die "找不到 JDK（需要 17 以上，用来跑 d8 / apksigner）"
JAVAEXE="$JAVA/bin/java.exe"; [ -x "$JAVAEXE" ] || JAVAEXE="$JAVA/bin/java"
JAVAC="$JAVA/bin/javac.exe";  [ -x "$JAVAC" ] || JAVAC="$JAVA/bin/javac"
KEYTOOL="$JAVA/bin/keytool.exe"; [ -x "$KEYTOOL" ] || KEYTOOL="$JAVA/bin/keytool"
PY="$(find_python)" || die "找不到 python（用来把 dex 塞进 apk）"

echo "JDK    : $JAVA"
echo "Python : $PY"
echo "SDK    : $SDK"

# --------------------------------------------------------------- 工具链安装
install_toolchain() {
  local ct="$SDK/cmdline-tools/latest"
  local sdkmanager_cp="$ct/lib/sdkmanager-classpath.jar"

  if [ ! -f "$sdkmanager_cp" ]; then
    say "下载 Android cmdline-tools"
    mkdir -p "$TOOL/dl" "$SDK/cmdline-tools"
    local zip="$TOOL/dl/cmdline-tools.zip"
    if [ ! -s "$zip" ]; then
      curl -fL --ssl-no-revoke --retry 3 --retry-delay 2 -o "$zip" "$CMDLINE_TOOLS_URL" \
        || die "下载失败。可手动下载后放到 $TOOL/dl/cmdline-tools.zip"
    fi
    unzip -q -o "$zip" -d "$SDK/cmdline-tools"
    # 压缩包里自带一层 cmdline-tools/，挪成标准的 latest/ 布局
    if [ -d "$SDK/cmdline-tools/cmdline-tools" ] && [ ! -d "$ct" ]; then
      move_dir "$SDK/cmdline-tools/cmdline-tools" "$ct"
    fi
    [ -f "$sdkmanager_cp" ] || die "cmdline-tools 结构不对，请删除 $TOOL 后重试"
  fi

  if [ ! -f "$ANDROID_JAR" ] || [ ! -x "$AAPT2" ]; then
    say "安装 platform-$COMPILE_SDK / build-tools-$BUILD_TOOLS（首次约 200 MB）"
    local sm_cp="$sdkmanager_cp"
    ( yes 2>/dev/null | "$JAVAEXE" -Dcom.android.sdklib.toolsdir="$ct" -classpath "$sm_cp" \
        com.android.sdklib.tool.sdkmanager.SdkManagerCli --sdk_root="$SDK" --licenses \
        >/dev/null 2>&1 ) || true
    "$JAVAEXE" -Dcom.android.sdklib.toolsdir="$ct" -classpath "$sm_cp" \
      com.android.sdklib.tool.sdkmanager.SdkManagerCli --sdk_root="$SDK" \
      "platforms;android-$COMPILE_SDK" "build-tools;$BUILD_TOOLS" \
      || die "sdkmanager 安装失败"
  fi

  [ -f "$ANDROID_JAR" ] || die "缺少 $ANDROID_JAR"
  [ -x "$AAPT2" ] || die "缺少 aapt2"
  [ -f "$D8_JAR" ] || die "缺少 d8.jar"
  [ -f "$APKSIGNER_JAR" ] || die "缺少 apksigner.jar"
}

# --------------------------------------------------------------------- 构建
build() {
  cd "$HERE" || die "进不去 $HERE"

  say "准备构建目录"
  mkdir -p build/gen build/classes build/dex build/out bin
  # 只清自己的中间产物，避免残留旧 class 被 dex 进去
  find build/classes -name '*.class' -delete 2>/dev/null || true
  find build/gen -name '*.java' -delete 2>/dev/null || true
  rm -f build/res.zip build/base.apk build/aligned.apk

  say "编译资源 (aapt2 compile)"
  "$AAPT2" compile --dir app/res -o build/res.zip

  say "链接资源 (aapt2 link)"
  "$AAPT2" link \
    -o build/base.apk \
    -I "$(rel "$ANDROID_JAR")" \
    --manifest app/AndroidManifest.xml \
    -R build/res.zip \
    --java build/gen \
    --min-sdk-version "$MIN_SDK" \
    --target-sdk-version "$COMPILE_SDK" \
    --version-code "$VERSION_CODE" \
    --version-name "$VERSION_NAME" \
    --auto-add-overlay

  say "编译 Java (javac)"
  local sources=()
  while IFS= read -r f; do sources+=("$f"); done < <(find app/java build/gen -name '*.java')
  [ ${#sources[@]} -gt 0 ] || die "没有找到 Java 源文件"
  "$JAVAC" -encoding UTF-8 -source 8 -target 8 -nowarn \
    -bootclasspath "$(rel "$ANDROID_JAR")" \
    -d build/classes "${sources[@]}" 2>&1 \
    | grep -v -E '已过时|obsolete|警告|warning' || true
  [ -f "build/classes/com/ta/workbench/MainActivity.class" ] || die "javac 编译失败"

  say "转换 dex (d8)"
  local classes=()
  while IFS= read -r f; do classes+=("$f"); done < <(find build/classes -name '*.class')
  "$JAVAEXE" -cp "$D8_JAR" com.android.tools.r8.D8 \
    --release --lib "$(rel "$ANDROID_JAR")" --min-api "$MIN_SDK" \
    --output build/dex "${classes[@]}"
  [ -f build/dex/classes.dex ] || die "d8 没有产出 classes.dex"

  say "把 dex 装进 apk"
  "$PY" tools/add_dex.py build/base.apk build/dex/classes.dex

  say "对齐 (zipalign)"
  "$ZIPALIGN" -p -f 4 build/base.apk build/aligned.apk

  say "签名 (apksigner)"
  mkdir -p "$(dirname "$KEYSTORE")"
  if [ ! -f "$KEYSTORE" ]; then
    "$KEYTOOL" -genkeypair -keystore "$KEYSTORE" -storepass android -keypass android \
      -alias androiddebugkey -keyalg RSA -keysize 2048 -validity 10000 \
      -dname "CN=TA Workbench Debug,O=TA,C=CN" >/dev/null 2>&1 \
      || die "生成调试证书失败"
  fi
  "$JAVAEXE" -cp "$APKSIGNER_JAR" com.android.apksigner.ApkSignerTool sign \
    --ks "$KEYSTORE" --ks-key-alias androiddebugkey \
    --ks-pass pass:android --key-pass pass:android \
    --min-sdk-version "$MIN_SDK" --v4-signing-enabled false \
    --out "bin/$APK_NAME" build/aligned.apk

  "$JAVAEXE" -cp "$APKSIGNER_JAR" com.android.apksigner.ApkSignerTool verify \
    --min-sdk-version "$MIN_SDK" --print-certs "bin/$APK_NAME" | head -4

  say "完成"
  ls -lh "bin/$APK_NAME" | sed 's/^/  /'
  printf '\n  装机： bash install.sh   或   adb install -r "%s"\n\n' "$HERE_M/bin/$APK_NAME"
}

case "${1:-}" in
  --clean-all) rm -rf "$TOOL" build bin; say "已清空工具链与产物" ;;
  --clean) rm -rf build ;;
  ""|--*) ;;
  *) die "未知参数：$1" ;;
esac

install_toolchain
build
