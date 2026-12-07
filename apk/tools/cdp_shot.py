"""通过 Chrome DevTools 协议给 WebView 截图 / 跑 JS。

模拟器跑在无窗口（headless）模式下时，`adb screencap` 抓到的是宿主虚拟屏而不是应用窗口，
这个脚本绕开它，直接从 WebView 的渲染层取图，顺带能读到布局尺寸。

前置：
    adb forward tcp:9222 localabstract:webview_devtools_remote_<$pid>   # pid 用 pidof com.ta.workbench

用法：
    python tools/cdp_shot.py --out shot.png
    python tools/cdp_shot.py --out shot.png --eval "location.hash='#holdings'"
    python tools/cdp_shot.py --info          # 只打印标题/视口尺寸/是否注入成功
"""
import argparse
import base64
import json
import sys
import urllib.request

import websocket  # websocket-client


def http_json(url: str):
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(url, timeout=5) as r:
        return json.loads(r.read().decode("utf-8"))


class Cdp:
    def __init__(self, ws_url: str):
        self.ws = websocket.create_connection(ws_url, timeout=20, suppress_origin=True)
        self.seq = 0

    def call(self, method: str, **params):
        self.seq += 1
        self.ws.send(json.dumps({"id": self.seq, "method": method, "params": params}))
        while True:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == self.seq:
                if "error" in msg:
                    raise RuntimeError(f"{method}: {msg['error']}")
                return msg.get("result", {})

    def eval(self, expr: str):
        res = self.call("Runtime.evaluate", expression=expr, returnByValue=True,
                        awaitPromise=True)
        return res.get("result", {}).get("value")

    def close(self):
        try:
            self.ws.close()
        except Exception:
            pass


INFO_JS = """
(function(){
  var s = document.getElementById('ta-mobile');
  return JSON.stringify({
    title: document.title,
    url: location.href,
    innerWidth: window.innerWidth,
    innerHeight: window.innerHeight,
    dpr: window.devicePixelRatio,
    scrollWidth: document.documentElement.scrollWidth,
    mobileCss: !!s,
    tabs: Array.prototype.map.call(document.querySelectorAll('.tab'), function(t){return t.textContent.trim()}),
    activeTab: (document.querySelector('.tab.on')||{}).textContent || null,
    bodyText: (document.body.innerText || '').slice(0, 400)
  });
})()
"""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=9222)
    ap.add_argument("--out", default="shot.png")
    ap.add_argument("--eval", default="")
    ap.add_argument("--info", action="store_true")
    ap.add_argument("--wait", type=float, default=0.6, help="执行 eval 后等待秒数")
    ap.add_argument("--emulate", default="",
                    help="临时覆盖视口，如 390x844，用来预览手机竖屏排版")
    ap.add_argument("--full", action="store_true", help="整页截图（含滚动区）")
    ap.add_argument("--url", default="", help="先导航到这个地址再截图")
    ap.add_argument("--reload", action="store_true",
                    help="覆盖视口后重载页面，避免旧帧残留导致的重复渲染")
    ap.add_argument("--dpr", type=float, default=2.0)
    args = ap.parse_args()

    targets = http_json(f"http://127.0.0.1:{args.port}/json")
    pages = [t for t in targets if t.get("type") == "page"] or targets
    if not pages:
        print("没有可用的 page target", file=sys.stderr)
        return 1
    page = pages[0]

    cdp = Cdp(page["webSocketDebuggerUrl"])
    try:
        cdp.call("Page.enable")
        cdp.call("Runtime.enable")
        if args.emulate:
            w, h = args.emulate.lower().split("x")
            cdp.call("Emulation.setDeviceMetricsOverride", width=int(w), height=int(h),
                     deviceScaleFactor=args.dpr, mobile=True)
        if args.url:
            cdp.call("Page.navigate", url=args.url)
            import time
            time.sleep(args.wait or 3)
        if args.reload:
            cdp.call("Page.reload", ignoreCache=True)
            import time
            time.sleep(args.wait or 2.5)
        if args.eval:
            val = cdp.eval(args.eval)
            if val is not None:
                print("eval:", val)
            import time
            time.sleep(args.wait)
        info = cdp.eval(INFO_JS)
        print(info)
        if not args.info:
            shot = cdp.call("Page.captureScreenshot", format="png",
                            captureBeyondViewport=bool(args.full),
                            fromSurface=True)
            with open(args.out, "wb") as f:
                f.write(base64.b64decode(shot["data"]))
            print("saved", args.out)
    finally:
        cdp.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
