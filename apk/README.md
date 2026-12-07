# 技术分析工作台 · 安卓客户端（连电脑版）

> **要离线版看 [`ondevice/`](ondevice/README.md)**：那个把 CPython、pandas、BM25 索引和行情库
> 全打进 APK，手机上自己起服务，断网也能用。下面这个是轻量外壳，只负责显示电脑上跑的服务。

把 `web/` 那套单页界面装进手机：一个原生外壳（WebView）＋ 一个能配置的服务器地址。
**计算仍然全部发生在电脑上** —— 索引、BM25+向量检索、DuckDB 行情库、回测内核、模型调用，
这些在 aarch64 的安卓上没法原样跑（sentence-transformers/DuckDB 的体积和内存都不是手机能承受的），
所以这个 APK 不做离线复刻，只做「把工作台揣兜里」。

```
apk/
├── build.sh / build.bat     一键打包（不依赖 Gradle / Android Studio）
├── install.sh / install.bat 装进模拟器并拉起
├── app/
│   ├── AndroidManifest.xml
│   ├── java/com/ta/workbench/MainActivity.java
│   └── res/                 图标、样式、明文流量策略
├── tools/
│   ├── make_icon.py         生成各密度启动图标
│   ├── add_dex.py           把 classes.dex 塞进 aapt2 产出的 apk
│   └── cdp_shot.py          走 devtools 给 WebView 截图 / 跑 JS（模拟器截屏失效时用）
├── screenshots/             模拟器实测截图
├── .toolchain/              自动下载的 Android SDK（gitignore）
├── build/                   中间产物（gitignore）
└── bin/ta-workbench.apk     产物（gitignore）
```

## 打包

```bash
cd apk
bash build.sh            # 或双击 build.bat
```

第一次运行会下载 Android cmdline-tools 并安装 `platforms;android-34` + `build-tools;35.0.0`
（约 250 MB，缓存在 `.toolchain/`，之后不再下载）。全流程走 aapt2 → javac → d8 → zipalign → apksigner，
签名用自动生成的调试证书（`.keystore/debug.jks`，口令 `android`）。

> build-tools 锁在 **35.0.0**：34.0.0 里的 R8 8.2 解析 JDK 25 的 javac 产物（匿名内部类）会抛
> `NullPointerException: String.length() ... is null`，35 的 R8 正常。换 JDK 时留意这一点。

环境要求：JDK 17+（脚本会自动去找 `jdk-25` / `jdk-21` / `jdk-17` / Android Studio 的 jbr）、
Git Bash、python（用来改 zip）。

常用参数：

```bash
bash build.sh --clean        # 清 build/ 重来
bash build.sh --clean-all    # 连工具链一起清掉
```

## 装到模拟器

```bash
# 1. 开模拟器（MuMu 12 第一个实例的 adb 端口是 16384）
"C:/Program Files/Netease/MuMu/nx_main/MuMuManager.exe" control -v 0 launch

# 2. 装
bash install.sh              # 默认 127.0.0.1:16384
TA_SERIAL=127.0.0.1:16416 bash install.sh    # 多开时的第二个实例
```

手动等价命令：

```bash
adb connect 127.0.0.1:16384
adb -s 127.0.0.1:16384 install -r apk/bin/ta-workbench.apk
adb -s 127.0.0.1:16384 shell am start -n com.ta.workbench/.MainActivity
```

## 先起后端

```bash
cd web
# 模拟器：绑 127.0.0.1 也够（10.0.2.2 在 QEMU NAT 里就是宿主机的 loopback）
uvicorn app:app --host 127.0.0.1 --port 8000
# 真机：必须 0.0.0.0，并放行 Windows 防火墙的 8000
uvicorn app:app --host 0.0.0.0 --port 8000
```

客户端的地址规则：

| 场景 | 填什么 |
|---|---|
| MuMu / Android 模拟器 | `http://10.0.2.2:8000`（默认，会自动探测） |
| 真机（同一 Wi-Fi） | `http://电脑局域网IP:8000` |

**已验证**：服务只绑 `127.0.0.1` 时，MuMu 里 `10.0.2.2:8000` 照样能通（实测 `/api/health` 返回 200），
所以本地测试不必改 `web/start.bat`；只有接真机才需要 `--host 0.0.0.0` + 放行防火墙。

首次启动会自动依次探测 `10.0.2.2:8000`、`127.0.0.1:8000`、`10.0.2.15:8000` 的 `/api/health`，
命中就直接进页面；都不通则停在错误页，点「服务器地址」手填。右上角半透明齿轮随时可以改地址。

如果服务端配了 `WEB_API_KEY`，这个外壳不带自定义请求头，页面会拿到 401 —— 局域网自用建议不设，
或者改成用反向代理加 Basic Auth。

## 实测记录（MuMu 12 / Android 12 / 1920×1080 横屏，280 dpi）

| 检查项 | 结果 |
|---|---|
| `adb install` / 启动 | 成功，冷启动约 1.2 s |
| 自动探测 `10.0.2.2:8000` | 命中，落到工作台首页 |
| 首页（知识库检索） | 9 本书的筛选标签正常，检索框 + 按钮一行装得下 |
| 自选盯盘 | 分组、评分、加减仓建议、AI 点评列全部渲染，无横向溢出 |
| 我的持仓 | 空仓态正常（总资产 ¥0.00 + 添加表单） |
| 模拟盘 | 3 只持仓、浮盈浮亏、资产曲线数据点均正确 |
| 站内检索（POST `/api/search`） | 3 条命中，首条「日本蜡烛图技术新解 P83」，106 ms |
| 手机竖屏视口（390×844） | 标签页不折行、chips 正常换行、无横向滚动条 |

截图见 `screenshots/`（`01`~`04` 是模拟器 1098 CSS px 下的四页，`05` 是竖屏视口预览）。

**抓图有个坑**：MuMu 用 headless 方式启动实例时，`adb screencap` 抓到的是宿主虚拟屏（永远是启动器桌面），
拿不到应用窗口。所以截图走 WebView 的 devtools 通道：

```bash
adb forward tcp:9222 localabstract:webview_devtools_remote_$(adb shell pidof com.ta.workbench | tr -d '\r')
python tools/cdp_shot.py --out shot.png                       # 截当前页面
python tools/cdp_shot.py --emulate 390x844 --dpr 2.75 --out phone.png   # 预览竖屏排版
python tools/cdp_shot.py --info --eval "document.querySelectorAll('.tab')[1].click()"
```

顺带一提：canvas 画的资产曲线在 CDP 截图里也是空白，但 `getImageData` 能数到 23 万多个已绘制像素，
是同一套 GPU 合层问题，不是页面没画出来。


## 外壳做了什么

- 全屏 WebView，`domStorage` / JS / 混合内容都开着，页面走同源相对路径，不需要改前端一行代码
- 连不上时给的是原生错误页（重试 / 改地址），不是 Chrome 那句 `ERR_CONNECTION_REFUSED`
- 窄屏样式现在写在页面里（`media (max-width: 860px)`），外壳不再注入 CSS，桌面端零改动
- 接管 `alert` / `confirm`（页面里删分组、重置模拟盘都用 `confirm`），换成原生对话框
- 返回键先问页面：详情页在栈顶时由页面自己退回列表（页面暴露 `window.__taBack`），
  再退 WebView 历史，最后才是「再按一次退出」
- 齿轮挪到右下角，避免压住手机上的吸顶标签栏
- 旋转/切后台不重载页面（`configChanges` + `onPause/onResume`）

## 改东西

| 想改 | 改哪 |
|---|---|
| 应用名 | `app/res/values/strings.xml` 的 `app_name` |
| 版本号 | `build.sh` 顶部 `VERSION_CODE` / `VERSION_NAME` |
| 包名 | `AndroidManifest.xml` 的 `package`、`MainActivity.java` 的首行 `package`、`apk/app/java/com/ta/workbench/` 目录名，以及 `install.sh` 里的 `PKG` |
| 图标 | 改 `tools/make_icon.py` 后 `python tools/make_icon.py` |
| 默认服务器 | `MainActivity.java` 的 `PROBES` 数组 |
| 窄屏样式 | `MainActivity.injectMobileCss()` 里的 CSS 与断点 |
| 版本号 | `build.sh` 顶部 `VERSION_CODE` / `VERSION_NAME` |

## 已知限制

- **离不开电脑**：后端不启动，App 只有错误页。这不是遗漏，是架构取舍。
- **不做离线缓存**：页面每次从服务加载，改了 `index.html` 立刻生效，不用重装 APK。
- **长连接**：`/api/ask/stream` 是 SSE，WebView 里正常；切后台会被系统挂起，回来需要重新提问。
- **AI 研判本来就慢**：首次约 30 秒，App 里没有额外超时，等到就行。
- **WebView 调试常开**：`setWebContentsDebuggingEnabled(true)` 是为了用 devtools 看现场，
  自用无妨；要分发给别人时记得删掉这行。
- **调试证书**：`debug.jks` 只适合自用，上架或分发要换正式签名，并自己保管 keystore。

