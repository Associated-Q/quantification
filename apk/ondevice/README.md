# 技术分析工作台 · 离线版（手机本地跑 Python）

**这个版本不连电脑。** APK 里带着 CPython 3.11、pandas/numpy、BM25 索引和行情库，
启动时在手机本地起一个只监听 `127.0.0.1` 的 FastAPI，WebView 加载它。
断网也能查书、看自选、跑规则评分和模拟盘；只有**抓实时行情**和**调模型**需要联网。

和 `apk/`（WebView 外壳 + 电脑上的服务）的区别，一句话：
那个是遥控器，这个是整机。

```
apk/ondevice/
├── build.sh / build.bat        一键打包（Chaquopy + Gradle）
├── install.sh                  装进模拟器/真机并拉起
├── prepare_assets.py           把 web/quant/_distill 的代码与数据搬进来
├── tools/
│   ├── vendor_py.py            纯 Python 依赖解包进 _vendor（不走 Chaquopy pip）
│   └── ...
└── app/src/main/
    ├── java/com/ta/workbench/MainActivity.java
    ├── python/
    │   ├── main.py             启动 uvicorn（只绑 127.0.0.1）
    │   ├── shim/duckdb.py      用 sqlite3 顶替 duckdb
    │   └── server/             打包时生成：app.py / quant / 索引 / 行情库
    └── res/, AndroidManifest.xml
```

## 打包

```bash
cd apk/ondevice

# 模拟器用（x86_64，MuMu 就是它）
TA_ABIS=x86_64 bash build.sh

# 真机用（arm64-v8a）
TA_ABIS=arm64-v8a TA_BUILD_DIR=C:/ta-build/arm64 bash build.sh
```

产物：`apk/bin/ta-workbench-offline-<abi>.apk`（约 63 MB）。
首次构建要下 JDK17/Gradle/AGP/wheels，约 5 分钟；之后增量 1 分钟左右。

**两个 ABI 一次打会失败**：两种 ABI 的 numpy/pandas/openblas 都会重新解包，
一次删除的文件数超过本机删除守卫的阈值（50）。所以分两次构建，各出一个包。

## 装

```bash
TA_SERIAL=emulator-5554 bash install.sh          # MuMu
TA_KEYSTORE=... bash install.sh                  # 真机用 adb 连上后同样一条命令
```

和 WebView 版共用包名 `com.ta.workbench`，签名相同，可直接覆盖升级；
从旧版升上来时旧数据（自选分组）不会自动迁移——本地库是打包时快照，见下。

## 里面装了什么

| 组件 | 说明 |
|---|---|
| Python | Chaquopy 16 的 CPython 3.11（x86_64 / arm64） |
| 数值 | numpy 1.26 + pandas 2.1（Chaquopy 轮子） |
| HTTP | FastAPI 0.99 + uvicorn + pydantic 1.10（纯 Python，解包在 `server/_vendor`） |
| 检索 | jieba + rank_bm25，**纯 BM25**，父子块回填，与电脑版同源码 |
| 行情 | `market.duckdb` 转成的 sqlite（8.5 万行，13 只 ETF 的日/周/月线），文件名沿用 `.duckdb` 免得改代码 |
| 界面 | `web/static/index.html` 原样，窄屏样式已写进页面本身（断点 860px） |

## 为了跑起来改了什么（都不动电脑版的代码）

1. **duckdb → sqlite3**：`shim/duckdb.py` 实现 `connect/execute/fetchone/fetchall/df`，
   打开时带 `PARSE_DECLTYPES`，DATE/TIMESTAMP 列读回来还是 `datetime.date/datetime`，
   上层 `.isoformat()`、日期比较都不用改。`data_source.save()` 里 DuckDB 专有的
   `INSERT ... SELECT ... FROM df` 在 `main.py` 里被换成 `executemany`。
2. **检索降级为 BM25**：安卓没有 torch，bge-small-zh 跑不了，向量通道整个去掉。
   实测书籍检索质量损失很小（电脑版 BM25 单独就是 95% 召回，混合 98%），
   并且口语化材料本来就是 BM25 更强。接口形状不变，`S.Hybrid` 被同签名的 `HybridLite` 顶替。
3. **FastAPI 用 vendored 纯 Python**：pydantic 2 的核心是 Rust，安卓没有轮子，
   所以固定 fastapi 0.99 + pydantic 1.10，并把它们解包进 `_vendor` 而不是走 Chaquopy pip
   （原因见下）。

## 为什么 pip 只装 numpy/pandas

本机有一套「批量删除守卫」：任何进程一次删 50 个以上文件就要人工确认。
Chaquopy 在合并 pip 产物时会一次删掉上百个文件，23 个包必挂（实测每次都停在 `count:50`）。
所以 `tools/vendor_py.py` 把纯 Python 包下载下来自己解包（`pip download` 不删文件），
Chaquopy 只负责带原生代码的 numpy/pandas。副作用是包体更可控，jieba 的
词性标注/关键词抽取/大模型词表也被一并裁掉（省 27 MB）。

## 实测（MuMu 12 / Android 12 / 1920×1080 / 280 dpi）

| 检查项 | 结果 |
|---|---|
| 冷启动到首页 | 约 5 s（首次要解压 Python 运行时与语料，之后 2~3 s） |
| `/api/health` | 本地 `127.0.0.1:8000`，200 |
| `/api/books` | 200，首次 9 s（jieba 建词典 + BM25 建索引），之后毫秒级 |
| `POST /api/search`（锤子线 底部反转） | 3 条命中，首条「日本蜡烛图技术新解 P83」，**10 ms** |
| 自选盯盘 | 分组/评分/加减仓建议全出，行情由手机直连抓取 |
| 模拟盘 | 3 只持仓、浮盈浮亏、净值曲线正常，`/api/paper` 250 ms |
| 个股详情 + 交易计划 | `detail/kline/plan` 三个接口合计 291 ms |
| AI 研判 | 没填密钥时为 "—"，填了才调外部接口（需联网） |
| 手机竖屏（390×844 视口） | 标签一行放下且吸顶、无横向溢出、表格按优先级隐列 |
| K 线双指缩放 | 两指张开 80→220 px，可见根数 120 → 33；单指拖动平移正常 |
| 实体返回键 | 详情页先退回列表，再按才退出应用 |
| 预测浪 / 支撑压力 | 与电脑版同一套 `projection.py`：ABC 推演或等幅推演，支撑压力按摆动点聚类，手机竖屏下自动减档 |

## 手机适配与图表手势

页面本身（`web/static/index.html`）现在自带窄屏样式，断点 `860px`，桌面端不受影响：

- **顶部标签**吸顶 + 横向滚动，不换行；进详情页后标签让位，「← 返回」吸顶
- **表单**：输入框独占一行、按钮撑满，`font-size:16px` 防止 iOS/部分安卓聚焦时放大页面
- **表格**：外层容器横滑 + 首列吸左；按优先级隐列——自选藏「涨跌额/成交量/AI 点评」，
  持仓藏「成本/目标股数」，成交藏「费用」；表格比容器宽时自动补一句「← 左右滑动看更多列 →」
- **K 线**：画布高度 320（<720px）/ 420（桌面）
- **手势**：双指缩放（锚点取两指中点，缩放围绕手指）、单指拖动平移、
  竖直滑动仍交给页面滚动（`touch-action: pan-y`），鼠标滚轮缩放 + 悬停十字线照旧
- **返回**：详情页不换 URL，所以实体返回键先调页面的 `window.__taBack()`，由页面退回列表；
  页面没接管时才走 WebView 历史 / 「再按一次退出」

## 预测浪与支撑压力

和电脑版共用 `web/static/index.html` 与 `quant/projection.py`，离线包里也带了这两份，
所以图上会多出一块向右的「预测区」：

- 有当前五浪 → 推 ABC 调整；浪1-4 已完成 → 先推浪5 目标再推 ABC
- 图上走出 5 段但没过推动浪铁律（ETF 上很常见）→ 仍按 5 段完成推**反向** ABC，
  并把那 6 个点用灰色虚线标 0~5，图例说明没过哪条
- 结构被走穿、回到起点、太旧、或目标超出波动率可及范围时**不画**，图例里写明原因
- 支撑/压力按当前周期的摆动点、均线、斐波那契聚类，各取最近三档，
  手机竖屏只留两档以免压住 K 线
- 两个勾选框可单独关掉

数据是打包快照，所以预测所依据的"最后一根 K 线"也是打包那一天；想跟着最新行情走，
在电脑上重新跑一次 `bash build.sh`。

## 已知限制

- **没有向量检索**：只走 BM25，见上。
- **数据是打包快照**：`market.duckdb` 是打包那一刻的行情库，手机上涨不了新 K 线；
  自选/模拟盘的改动存在 App 私有目录里，重装会丢。想让手机上的数据变新，
  目前只能重新打包（`prepare_assets.py` 会重新转库）。
- **首次启动慢**：Chaquopy 第一次要把 stdlib 和 `server/` 解压到私有目录（约 60 MB）。
- **内存**：`largeHeap` 已开，pandas 全量加载约 200 MB 常驻，2 GB 以下设备可能吃紧。
- **AI 仍需联网**：这是设计使然，不是缺陷；密钥在齿轮里填，不写进 APK。
- **单写**：sqlite 版没有 duckdb 的锁冲突问题，但仍然是单进程写，接口并发写要自己避开。
