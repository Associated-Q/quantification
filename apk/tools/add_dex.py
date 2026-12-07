"""把 classes.dex 塞进 aapt2 产出的 base.apk。

aapt2 只写资源，dex 得自己加进去；这里用标准库 zipfile，避免依赖 zip/7z。
用法： python add_dex.py <base.apk> <classes.dex> [more.dex ...]
"""
import shutil
import sys
import zipfile


def main(argv):
    if len(argv) < 3:
        print("usage: add_dex.py <apk> <dex> [dex...]", file=sys.stderr)
        return 2
    apk_path = argv[1]
    tmp = apk_path + ".tmp"
    with zipfile.ZipFile(apk_path, "r") as src, zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as dst:
        for item in src.infolist():
            dst.writestr(item, src.read(item.filename))
        for dex in argv[2:]:
            name = dex.rsplit("/", 1)[-1].rsplit("\\", 1)[-1]
            dst.write(dex, name)
    shutil.move(tmp, apk_path)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
