package com.ta.workbench;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.DialogInterface;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.res.ColorStateList;
import android.graphics.Color;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.InputType;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.JsResult;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceError;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.ValueCallback;
import android.webkit.WebViewClient;
import android.widget.CheckBox;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.ScrollView;
import android.widget.TextView;
import android.widget.Toast;

import com.chaquo.python.PyObject;
import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

import org.json.JSONObject;

/**
 * 技术分析工作台 · 离线客户端。
 *
 * 计算全在本机：APK 里带 CPython 3.11（Chaquopy）、pandas/numpy、BM25 索引和行情库，
 * 启动时在后台线程拉起 FastAPI（只监听 127.0.0.1），WebView 直接加载它。
 * 齿轮里可以把引擎切回「电脑上的服务」，方便调试。
 */
public class MainActivity extends Activity {

    private static final String PREFS = "cfg";
    private static final String KEY_MODE = "mode";           // local | remote
    private static final String KEY_SERVER = "server";
    private static final String KEY_AI_KEY = "ai_key";
    private static final String KEY_AI_BASE = "ai_base";
    private static final String KEY_AI_MODEL = "ai_model";
    private static final String LOCAL_URL = "http://127.0.0.1:8000";
    private static final int LOCAL_PORT = 8000;

    private static final int C_BG = 0xFF0B0F16;
    private static final int C_CARD = 0xFF131924;
    private static final int C_FG = 0xFFE6E9EF;
    private static final int C_MUTED = 0xFF8A93A6;
    private static final int C_LINE = 0xFF222A38;
    private static final int C_ACCENT = 0xFF4FB3A0;

    private WebView web;
    private ProgressBar progress;
    private LinearLayout overlay;
    private ProgressBar overlaySpinner;
    private TextView overlayTitle;
    private TextView overlayMsg;
    private LinearLayout overlayActions;
    private SharedPreferences prefs;

    private final Handler ui = new Handler(Looper.getMainLooper());
    private volatile boolean localStarting = false;
    private String server = LOCAL_URL;
    private long lastBackAt = 0L;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        WebView.setWebContentsDebuggingEnabled(true);
        getWindow().setStatusBarColor(C_BG);
        getWindow().setNavigationBarColor(C_BG);
        prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        buildUi();
        if ("remote".equals(prefs.getString(KEY_MODE, "local"))) {
            String url = prefs.getString(KEY_SERVER, "http://10.0.2.2:8000");
            server = url;
            open(url);
        } else {
            startLocalEngine();
        }
    }

    // ---------------------------------------------------------------- UI

    private void buildUi() {
        FrameLayout root = new FrameLayout(this);
        root.setBackgroundColor(C_BG);

        web = new WebView(this);
        web.setBackgroundColor(C_BG);
        root.addView(web, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        configureWeb();

        progress = new ProgressBar(this, null, android.R.attr.progressBarStyleHorizontal);
        progress.setMax(100);
        progress.setProgressTintList(ColorStateList.valueOf(C_ACCENT));
        progress.setBackgroundColor(C_LINE);
        FrameLayout.LayoutParams plp = new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, dp(2));
        plp.gravity = Gravity.TOP;
        root.addView(progress, plp);

        overlay = new LinearLayout(this);
        overlay.setOrientation(LinearLayout.VERTICAL);
        overlay.setGravity(Gravity.CENTER);
        overlay.setBackgroundColor(C_BG);
        int pad = dp(26);
        overlay.setPadding(pad, pad, pad, pad);

        overlaySpinner = new ProgressBar(this);
        LinearLayout.LayoutParams spinLp = new LinearLayout.LayoutParams(dp(34), dp(34));
        spinLp.bottomMargin = dp(16);
        overlay.addView(overlaySpinner, spinLp);

        overlayTitle = new TextView(this);
        overlayTitle.setTextColor(C_FG);
        overlayTitle.setTextSize(TypedValue.COMPLEX_UNIT_SP, 16);
        overlayTitle.setTypeface(Typeface.DEFAULT_BOLD);
        overlayTitle.setGravity(Gravity.CENTER);
        overlay.addView(overlayTitle);

        overlayMsg = new TextView(this);
        overlayMsg.setTextColor(C_MUTED);
        overlayMsg.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12.5f);
        overlayMsg.setGravity(Gravity.CENTER);
        overlayMsg.setLineSpacing(dp(3), 1f);
        LinearLayout.LayoutParams msgLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        msgLp.topMargin = dp(10);
        overlay.addView(overlayMsg, msgLp);

        overlayActions = new LinearLayout(this);
        overlayActions.setOrientation(LinearLayout.HORIZONTAL);
        overlayActions.setGravity(Gravity.CENTER);
        LinearLayout.LayoutParams actLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        actLp.topMargin = dp(20);
        overlay.addView(overlayActions, actLp);

        TextView retry = pill("重试", true);
        retry.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                if ("remote".equals(prefs.getString(KEY_MODE, "local"))) open(server);
                else startLocalEngine();
            }
        });
        overlayActions.addView(retry);

        TextView settings = pill("设置", false);
        LinearLayout.LayoutParams sLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        sLp.leftMargin = dp(10);
        settings.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                showSettings();
            }
        });
        overlayActions.addView(settings, sLp);

        root.addView(overlay, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

        TextView gear = new TextView(this);
        gear.setText("\u2699");
        gear.setTextSize(TypedValue.COMPLEX_UNIT_SP, 17);
        gear.setTextColor(C_MUTED);
        gear.setGravity(Gravity.CENTER);
        GradientDrawable gd = new GradientDrawable();
        gd.setShape(GradientDrawable.OVAL);
        gd.setColor(0xCC131924);
        gd.setStroke(dp(1), C_LINE);
        gear.setBackground(gd);
        gear.setAlpha(0.5f);
        gear.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                showSettings();
            }
        });
        // 放右下角：顶部在手机上是吸顶标签栏，齿轮压上去会挡到「模拟盘」
        FrameLayout.LayoutParams glp = new FrameLayout.LayoutParams(dp(38), dp(38));
        glp.gravity = Gravity.BOTTOM | Gravity.END;
        glp.bottomMargin = dp(20);
        glp.rightMargin = dp(12);
        root.addView(gear, glp);

        setContentView(root);
    }

    private TextView pill(String text, boolean primary) {
        TextView v = new TextView(this);
        v.setText(text);
        v.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
        v.setGravity(Gravity.CENTER);
        v.setPadding(dp(22), dp(11), dp(22), dp(11));
        GradientDrawable gd = new GradientDrawable();
        gd.setCornerRadius(dp(9));
        if (primary) {
            gd.setColor(C_ACCENT);
            gd.setStroke(dp(1), C_ACCENT);
            v.setTextColor(Color.WHITE);
        } else {
            gd.setColor(C_CARD);
            gd.setStroke(dp(1), C_LINE);
            v.setTextColor(C_FG);
        }
        v.setBackground(gd);
        v.setClickable(true);
        v.setFocusable(true);
        return v;
    }

    private int dp(int v) {
        return Math.round(v * getResources().getDisplayMetrics().density);
    }

    // ------------------------------------------------------------ WebView

    private void configureWeb() {
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setDatabaseEnabled(true);
        s.setUseWideViewPort(true);
        s.setLoadWithOverviewMode(true);
        s.setSupportZoom(false);
        s.setBuiltInZoomControls(false);
        s.setTextZoom(100);
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_ALWAYS_ALLOW);
        s.setCacheMode(WebSettings.LOAD_DEFAULT);

        web.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                String url = request.getUrl().toString();
                if (url.startsWith("http://") || url.startsWith("https://")) return false;
                try {
                    startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(url)));
                } catch (Exception ignored) {
                }
                return true;
            }

            @Override
            public void onPageFinished(WebView view, String url) {
                progress.setVisibility(View.GONE);
                hideOverlay();
            }

            @Override
            public void onReceivedError(WebView view, WebResourceRequest request,
                                        WebResourceError error) {
                if (request.isForMainFrame()) {
                    progress.setVisibility(View.GONE);
                    fail("页面打不开", "地址：" + server
                            + "\n\n如果引擎还在启动，等几秒点重试；"
                            + "也可以在「设置」里切回电脑上的服务。");
                }
            }
        });

        web.setWebChromeClient(new WebChromeClient() {
            @Override
            public boolean onJsAlert(WebView view, String url, String message,
                                     final JsResult result) {
                new AlertDialog.Builder(MainActivity.this)
                        .setMessage(message)
                        .setPositiveButton("好", new DialogInterface.OnClickListener() {
                            public void onClick(DialogInterface d, int w) {
                                result.confirm();
                            }
                        })
                        .show();
                return true;
            }

            @Override
            public boolean onJsConfirm(WebView view, String url, String message,
                                       final JsResult result) {
                new AlertDialog.Builder(MainActivity.this)
                        .setMessage(message)
                        .setPositiveButton("确定", new DialogInterface.OnClickListener() {
                            public void onClick(DialogInterface d, int w) {
                                result.confirm();
                            }
                        })
                        .setNegativeButton("取消", new DialogInterface.OnClickListener() {
                            public void onClick(DialogInterface d, int w) {
                                result.cancel();
                            }
                        })
                        .show();
                return true;
            }

            @Override
            public void onProgressChanged(WebView view, int newProgress) {
                progress.setVisibility(View.VISIBLE);
                progress.setProgress(newProgress);
                if (newProgress >= 100) progress.setVisibility(View.GONE);
            }
        });
    }

    // -------------------------------------------------------- 本地引擎

    private void startLocalEngine() {
        if (localStarting) return;
        localStarting = true;
        showOverlay("正在启动本地引擎…",
                "第一次启动要解压 Python 运行时和语料（约 25 MB），会慢一些；之后几秒就绪。",
                0);
        Thread t = new Thread(new Runnable() {
            public void run() {
                String err = null;
                try {
                    if (!Python.isStarted()) Python.start(new AndroidPlatform(MainActivity.this));
                    Python.getInstance().getModule("main")
                            .callAttr("start", LOCAL_PORT,
                                    prefs.getString(KEY_AI_BASE, ""),
                                    prefs.getString(KEY_AI_KEY, ""),
                                    prefs.getString(KEY_AI_MODEL, ""))
                            .toString();
                } catch (Throwable e) {
                    err = e.getClass().getSimpleName() + ": " + e.getMessage();
                }
                if (err != null) {
                    final String e2 = err;
                    ui.post(new Runnable() {
                        public void run() {
                            localStarting = false;
                            fail("本地引擎起不来", e2);
                        }
                    });
                    return;
                }
                // 轮询 /api/health，最长 90 秒
                String last = "";
                for (int i = 0; i < 225; i++) {
                    try {
                        JSONObject st = new JSONObject(
                                Python.getInstance().getModule("main").callAttr("status").toString());
                        if (st.optBoolean("ready")) {
                            ui.post(new Runnable() {
                                public void run() {
                                    localStarting = false;
                                    server = LOCAL_URL;
                                    open(LOCAL_URL);
                                }
                            });
                            return;
                        }
                        String e = st.optString("error", "");
                        if (e.length() > 0) last = e;
                    } catch (Throwable e) {
                        last = String.valueOf(e.getMessage());
                    }
                    try {
                        Thread.sleep(400);
                    } catch (InterruptedException ignored) {
                    }
                }
                final String msg = last.length() > 0 ? last : "启动超时（90 秒）";
                ui.post(new Runnable() {
                    public void run() {
                        localStarting = false;
                        fail("本地引擎没起来", msg + "\n\n可以点「设置」切到电脑上的服务。");
                    }
                });
            }
        }, "ta-engine");
        t.start();
    }

    // --------------------------------------------------------------- 连接

    private void open(String base) {
        server = base;
        showOverlay("正在加载…", base, 0);
        web.loadUrl(base + "/");
    }

    // ------------------------------------------------------------- overlay

    private void showOverlay(String title, String msg, int state) {
        overlay.setVisibility(View.VISIBLE);
        overlayTitle.setText(title);
        overlayMsg.setText(msg);
        overlaySpinner.setVisibility(state == 0 ? View.VISIBLE : View.GONE);
        overlayActions.setVisibility(state == 0 ? View.GONE : View.VISIBLE);
    }

    private void hideOverlay() {
        overlay.setVisibility(View.GONE);
    }

    private void fail(String title, String msg) {
        showOverlay(title, msg, 1);
    }

    // ------------------------------------------------------------ settings

    private void showSettings() {
        boolean remote = "remote".equals(prefs.getString(KEY_MODE, "local"));

        ScrollView scroll = new ScrollView(this);
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        int pad = dp(20);
        box.setPadding(pad, dp(8), pad, 0);

        TextView hint = new TextView(this);
        hint.setText("默认在手机本地跑；切到「电脑上的服务」时填电脑地址（模拟器用 10.0.2.2:8000，"
                + "真机用电脑局域网 IP，服务需以 --host 0.0.0.0 启动）。");
        hint.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12.5f);
        hint.setTextColor(C_MUTED);
        hint.setLineSpacing(dp(3), 1f);
        box.addView(hint);

        final CheckBox useRemote = new CheckBox(this);
        useRemote.setText("使用电脑上的服务");
        useRemote.setChecked(remote);
        useRemote.setTextColor(C_FG);
        LinearLayout.LayoutParams cLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        cLp.topMargin = dp(8);
        box.addView(useRemote, cLp);

        final EditText addr = new EditText(this);
        addr.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        addr.setText(prefs.getString(KEY_SERVER, "http://10.0.2.2:8000"));
        addr.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
        addr.setTextColor(C_FG);
        box.addView(addr);

        TextView aiHint = new TextView(this);
        aiHint.setText("模型接口（可选，留空则 AI 相关按钮不可用；不会写进 APK）");
        aiHint.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        aiHint.setTextColor(C_MUTED);
        LinearLayout.LayoutParams hLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        hLp.topMargin = dp(14);
        box.addView(aiHint, hLp);

        final EditText key = new EditText(this);
        key.setHint("API Key");
        key.setText(prefs.getString(KEY_AI_KEY, ""));
        key.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
        key.setTextColor(C_FG);
        key.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_PASSWORD);
        box.addView(key);

        final EditText base = new EditText(this);
        base.setHint("Base URL，例如 https://xxx/v1");
        base.setText(prefs.getString(KEY_AI_BASE, ""));
        base.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
        base.setTextColor(C_FG);
        box.addView(base);

        final EditText model = new EditText(this);
        model.setHint("模型名");
        model.setText(prefs.getString(KEY_AI_MODEL, ""));
        model.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
        model.setTextColor(C_FG);
        box.addView(model);

        scroll.addView(box);

        new AlertDialog.Builder(this)
                .setTitle("设置")
                .setView(scroll)
                .setPositiveButton("保存并重载", new DialogInterface.OnClickListener() {
                    public void onClick(DialogInterface d, int w) {
                        prefs.edit()
                                .putString(KEY_MODE, useRemote.isChecked() ? "remote" : "local")
                                .putString(KEY_SERVER, normalize(addr.getText().toString()))
                                .putString(KEY_AI_KEY, key.getText().toString().trim())
                                .putString(KEY_AI_BASE, base.getText().toString().trim())
                                .putString(KEY_AI_MODEL, model.getText().toString().trim())
                                .apply();
                        pushAiEnv();
                        if (useRemote.isChecked()) {
                            server = normalize(addr.getText().toString());
                            open(server);
                        } else {
                            startLocalEngine();
                        }
                    }
                })
                .setNegativeButton("取消", null)
                .show();
    }

    /** 密钥改了不用重启：后端每次请求都现读 os.environ。 */
    private void pushAiEnv() {
        try {
            PyObject main = Python.getInstance().getModule("main");
            main.callAttr("set_env", "OCR_API_KEY", prefs.getString(KEY_AI_KEY, ""));
            main.callAttr("set_env", "OCR_API_BASE", prefs.getString(KEY_AI_BASE, ""));
            main.callAttr("set_env", "LLM_MODEL", prefs.getString(KEY_AI_MODEL, ""));
            main.callAttr("set_env", "OCR_MODEL", prefs.getString(KEY_AI_MODEL, ""));
        } catch (Throwable ignored) {
        }
    }

    private static String normalize(String raw) {
        String s = raw == null ? "" : raw.trim();
        if (s.length() == 0) return "";
        if (!s.startsWith("http://") && !s.startsWith("https://")) s = "http://" + s;
        while (s.endsWith("/")) s = s.substring(0, s.length() - 1);
        return s;
    }

    private void toast(String msg) {
        Toast.makeText(this, msg, Toast.LENGTH_SHORT).show();
    }

    // ---------------------------------------------------------------- 生命周期

    @Override
    public void onBackPressed() {
        if (overlay.getVisibility() == View.VISIBLE && web.getUrl() != null) {
            hideOverlay();
            return;
        }
        // 先问页面：详情页在栈顶时，页面自己退回列表（详情不换 URL，不能只靠 goBack）
        web.evaluateJavascript("(window.__taBack && window.__taBack()) ? 1 : 0",
                new ValueCallback<String>() {
                    @Override
                    public void onReceiveValue(String value) {
                        if (value != null && value.contains("1")) return;
                        handleBackFallback();
                    }
                });
    }

    private void handleBackFallback() {
        if (web != null && web.canGoBack()) {
            web.goBack();
            return;
        }
        long now = System.currentTimeMillis();
        if (now - lastBackAt < 2000) {
            MainActivity.super.onBackPressed();
        } else {
            lastBackAt = now;
            toast("再按一次退出");
        }
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (web != null) web.onResume();
    }

    @Override
    protected void onPause() {
        super.onPause();
        if (web != null) web.onPause();
    }

    @Override
    protected void onDestroy() {
        if (web != null) {
            web.setWebChromeClient(null);
            web.destroy();
            web = null;
        }
        super.onDestroy();
    }
}
