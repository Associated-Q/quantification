"""逐票导出 K 线画布 + 浪型摘要，用来看「画出来的浪到底像不像趋势」。

复用 cdp_shot 的 CDP 客户端：连一次、循环切票，直接取 canvas.toDataURL，
不依赖页面截图（模拟器无窗口时 screencap 抓不到应用窗口）。

用法：
    python apk/tools/wave_shots.py --out-dir logs/wave_audit
    python apk/tools/wave_shots.py --out-dir ... --symbols sh510300,sh516080
"""
import argparse
import base64
import json
import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from cdp_shot import Cdp, http_json  # noqa: E402


def page_ws(port):
    for target in http_json("http://127.0.0.1:%d/json" % port):
        if target.get("type") == "page":
            return target["webSocketDebuggerUrl"]
    raise RuntimeError("没有找到可调试的页面，先启动浏览器/模拟器")


SHOW_JS = """(function(sym){
  window.__shotDone = false;
  showDetail(sym, 'watch').then(function(){
    var t = setInterval(function(){
      if (window.KChart && KChart.data && KChart.data.length &&
          document.getElementById('view-detail').classList.contains('on')) {
        clearInterval(t); window.__shotDone = true;
      }
    }, 200);
  }).catch(function(e){ window.__shotDone = 'err:' + e; });
  return 'started';
})('%s')"""

META_JS = """(function(){
  var w = KChart.wave || {};
  return JSON.stringify({
    valid: !!w.valid,
    pattern: w.pattern || '',
    why: w.why || '',
    degree: (w.degrees || []).map(function(d){ return d.name + d.count; }).join('/'),
    groups: (w.groups || []).length,
    relaxed: (w.relaxed || []).length,
    candidate: (w.candidate || []).length,
    forecast: (w.forecast && w.forecast.ok) ? (w.forecast.basis + ' | ' +
      (w.forecast.points || []).map(function(p){ return p.label + p.price; }).join('→')) : '',
    bars: KChart.data.length,
    period: KChart.period
  });
})()"""


def capture(cdp, sym):
    cdp.eval(SHOW_JS % sym)
    for _ in range(60):
        time.sleep(0.35)
        st = cdp.eval("window.__shotDone")
        if st is True:
            break
        if isinstance(st, str) and st.startswith("err"):
            return None, {"error": st}
    # 等这一帧画完（预测区、标签都在 draw 里）
    time.sleep(1.2)
    meta = cdp.eval(META_JS)
    data = cdp.eval("document.getElementById('kchart').toDataURL('image/png')")
    if not data or not data.startswith("data:image/png;base64,"):
        return None, {"error": "no canvas"}
    return base64.b64decode(data.split(",", 1)[1]), (json.loads(meta) if meta else {})


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=9223)
    ap.add_argument("--out-dir", default="logs/wave_audit")
    ap.add_argument("--symbols", default="")
    ap.add_argument("--sleep", type=float, default=0.6)
    args = ap.parse_args()

    if args.symbols:
        syms = [s.strip() for s in args.symbols.split(",") if s.strip()]
    else:
        import urllib.request
        op = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        groups = []
        for gid in range(1, 12):
            try:
                with op.open("http://127.0.0.1:8000/api/watchlist?group_id=%d" % gid, timeout=20) as r:
                    groups.extend(json.load(r).get("items") or [])
            except Exception:
                break
        seen, syms = set(), []
        for it in groups:
            s = it.get("symbol")
            if s and s not in seen:
                seen.add(s)
                syms.append(s)

    os.makedirs(args.out_dir, exist_ok=True)
    cdp = Cdp(page_ws(args.port))
    cdp.call("Page.enable")
    cdp.call("Runtime.enable")
    cdp.call("Emulation.setDeviceMetricsOverride", width=1100, height=900,
             deviceScaleFactor=1.25, mobile=False)
    meta_all = {}
    try:
        for i, sym in enumerate(syms, 1):
            png, meta = capture(cdp, sym)
            if png:
                with open(os.path.join(args.out_dir, sym + ".png"), "wb") as f:
                    f.write(png)
            meta_all[sym] = meta
            print("[%2d/%d] %-9s %s" % (i, len(syms), sym,
                                        (meta or {}).get("error") or
                                        "浪组%s 放%s 候选%s" % (meta.get("groups"),
                                                              meta.get("relaxed"),
                                                              meta.get("candidate"))))
            time.sleep(args.sleep)
    finally:
        cdp.close()
    with open(os.path.join(args.out_dir, "meta.json"), "w", encoding="utf-8") as f:
        json.dump(meta_all, f, ensure_ascii=False, indent=1)
    print("done ->", args.out_dir)


if __name__ == "__main__":
    main()
