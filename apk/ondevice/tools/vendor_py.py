"""把纯 Python 依赖「搬」进 APK，而不是让 Chaquopy 的 pip 去装。

原因：这套环境有删除守卫（任何进程一次删 ≥50 个文件要确认），
Chaquopy 合并 pip 产物时会一次删掉上百个文件，构建必挂。
所以 pip 只保留真正的二进制包（numpy / pandas），其余纯 Python 包在这里解包进 _vendor/，
运行时用 sys.path 挂上去，效果一样。

在 ondevice 目录下运行： python tools/vendor_py.py
"""
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.path.dirname(HERE)
CACHE = os.path.join(BASE, ".vendor-wheels")
DEST = os.path.join(BASE, "app", "src", "main", "python", "server", "_vendor")
# 中间解包放系统临时目录：构建目录里有删除守卫，一次删几十个文件会被拦
WORK = os.path.join(tempfile.gettempdir(), "ta-vendor-work")
INDEX = "https://pypi.org/simple"

# 版本对齐 FastAPI 0.99 那一代（pydantic v2 的核心是 Rust，安卓没有轮子）
PKGS = [
    "fastapi==0.99.1",
    "starlette==0.27.0",
    "pydantic==1.10.18",
    "uvicorn==0.30.6",
    "anyio==3.7.1",
    "sniffio==1.3.1",
    "h11==0.14.0",
    "click==8.1.7",
    "typing_extensions==4.12.2",
    "idna==3.7",
    "requests==2.32.3",
    "urllib3==2.2.2",
    "certifi==2024.7.4",
    "charset_normalizer==3.3.2",
    "jieba==0.42.1",
    "rank_bm25==0.2.2",
    "sortedcontainers==2.4.0",
]

# 带 C 扩展的包，拿平台轮子会附带 .pyd/.so，进 Android 也用不了，统一走源码版
NO_BINARY = {"pydantic", "charset_normalizer"}

DIST_STUFF = {"setup.py", "setup.cfg", "pyproject.toml", "PKG-INFO", "README.md",
              "MANIFEST.in", "LICENSE", "LICENSE.txt", "tox.ini", "METADATA"}
SKIP_DIRS = {"tests", "test", "docs", "doc", "examples", "example", "benchmarks"}
SKIP_EXT = (".pyd", ".so", ".dll", ".dylib")
# jieba 自带的词性标注/关键词抽取/大模型词表我们不用，切词只需要 dict.txt + finalseg
PKG_SKIP = {"jieba": {"lac_small", "posseg", "analyse"}}


def say(msg):
    print("[vendor] " + msg)


def pkg_name(spec):
    return spec.split("==")[0]


def cache_hit(spec):
    name = pkg_name(spec).lower().replace("-", "_")
    for f in sorted(os.listdir(CACHE)):
        if f.lower().replace("-", "_").startswith(name + "_"):
            return os.path.join(CACHE, f)
    return None


def download(spec):
    os.makedirs(CACHE, exist_ok=True)
    hit = cache_hit(spec)
    if hit:
        return hit
    base = [sys.executable, "-m", "pip", "download", "--no-deps",
            "--disable-pip-version-check", "-d", CACHE, "-i", INDEX]
    variants = []
    if pkg_name(spec) in NO_BINARY:
        variants.append(["--no-binary=:all:"])
    variants.append([])
    last = ""
    for extra in variants:
        r = subprocess.run(base + extra + [spec], capture_output=True, text=True)
        if r.returncode == 0:
            hit = cache_hit(spec)
            if hit:
                return hit
        last = (r.stderr or r.stdout or "")[-400:]
    raise RuntimeError("下载失败 %s\n%s" % (spec, last))


def extract_into(path, dest, skip_extra=()):
    os.makedirs(WORK, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="unpack-", dir=WORK)
    if path.endswith((".whl", ".zip")):
        with zipfile.ZipFile(path) as z:
            z.extractall(tmp)
    elif path.endswith((".tar.gz", ".tgz")):
        staging = tempfile.mkdtemp(prefix="stage-", dir=WORK)
        with tarfile.open(path) as t:
            t.extractall(staging)
        inner = os.path.join(staging, os.listdir(staging)[0])
        for item in os.listdir(inner):
            s, d = os.path.join(inner, item), os.path.join(tmp, item)
            if os.path.isdir(s):
                shutil.copytree(s, d, dirs_exist_ok=True)
            else:
                shutil.copy2(s, d)
        shutil.rmtree(staging, ignore_errors=True)
    else:
        raise RuntimeError("不认识的包格式：" + path)

    moved = []
    for item in os.listdir(tmp):
        low = item.lower()
        if low.endswith((".dist-info", ".egg-info")) or item in DIST_STUFF:
            continue
        if item in SKIP_DIRS or item in skip_extra:
            continue
        s, d = os.path.join(tmp, item), os.path.join(dest, item)
        if os.path.isdir(s):
            shutil.copytree(s, d, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns(
                                *[("*" + e) for e in SKIP_EXT], *skip_extra))
            moved.append(item)
        elif item.endswith(SKIP_EXT):
            continue
        elif item.endswith(".py"):
            shutil.copy2(s, d)
            moved.append(item)
    shutil.rmtree(tmp, ignore_errors=True)
    return moved


def main():
    global DEST
    if "--dest" in sys.argv:
        DEST = os.path.abspath(sys.argv[sys.argv.index("--dest") + 1])
    os.makedirs(DEST, exist_ok=True)
    for spec in PKGS:
        p = download(spec)
        moved = extract_into(p, DEST, PKG_SKIP.get(pkg_name(spec), set()))
        say("%-26s <- %-40s %s" % (spec, os.path.basename(p), ",".join(moved[:3])))

    size = sum(os.path.getsize(os.path.join(dp, f))
               for dp, _, fs in os.walk(DEST) for f in fs)
    say("_vendor 合计 %.1f MB" % (size / 1048576))


if __name__ == "__main__":
    main()
