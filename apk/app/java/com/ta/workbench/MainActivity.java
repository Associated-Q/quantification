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
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONObject;

import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;

/**
 * 技术分析工作台 · 安卓客户端。
 *
 * 计算全在电脑上的 Python 服务里跑（索引、回测、DuckDB、模型调用都不可能在手机上复刻），
 * 这个 APK 是一层原生外壳：全屏 WebView 直接加载服务页面，附带服务器地址配置、连通性探测、
 * 断线重试和窄屏排版补丁。
 */
public class MainActivity extends Activity {

    private static final String PREFS = "cfg";
    private static final String KEY_SERVER = "server";
    private static final String[] PROBES = {
            "http://10.0.2.2:8000",   // 模拟器（QEMU 用户态 NAT）指向宿主机 127.0.0.1
            "http://127.0.0.1:8000",  // 后端就跑在同一台机器上
            "http://10.0.2.15:8000"   // 兜底：模拟器自身网卡地址
    };

    private static final int C_BG = 0xFF0B0F16;
    private static final int C_CARD = 0xFF131924;
    private static final int C_FG = 0xFFE6E9EF;
    private static final int C_MUTED = 0xFF8A93A6;
    private static final int C_LINE = 0xFF222A38;
    private static final int C_ACCENT = 0xFF4FB3A0;

    private static final int STATE_LOADING = 0;
    private static final int STATE_ERROR = 1;

    private WebView web;
    private ProgressBar progress;
    private LinearLayout overlay;
    private ProgressBar overlaySpinner;
    private TextView overlayTitle;
    private TextView overlayMsg;
    private LinearLayout overlayActions;
    private SharedPreferences prefs;
    private String server = "";
    private long lastBackAt = 0L;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        WebView.setWebContentsDebuggingEnabled(true);  // 便于 adb + devtools 调试这台"手机上跑的网页"
        getWindow().setStatusBarColor(C_BG);
        getWindow().setNavigationBarColor(C_BG);
        prefs = getSharedPreferences(PREFS, MODE_PRIVATE);
        buildUi();
        String saved = prefs.getString(KEY_SERVER, "");
        if (saved != null && saved.length() > 0) {
            server = saved;
            open(saved);
        } else {
            autoDetect();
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
        int pad = dp(30);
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
        overlayMsg.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        overlayMsg.setGravity(Gravity.CENTER);
        overlayMsg.setLineSpacing(dp(3), 1f);
        LinearLayout.LayoutParams msgLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        msgLp.topMargin = dp(10);
        overlay.addView(overlayMsg, msgLp);

        overlayActions = new LinearLayout(this);
        overlayActions.setOrientation(LinearLayout.HORIZONTAL);
        overlayActions.setGravity(Gravity.CENTER);
        LinearLayout.LayoutParams actLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        actLp.topMargin = dp(22);
        overlay.addView(overlayActions, actLp);

        TextView retry = pill("重试", true);
        retry.setOnClickListener(new View.OnClickListener() {
            public void onClick(View v) {
                if (server != null && server.length() > 0) open(server);
                else autoDetect();
            }
        });
        overlayActions.addView(retry);

        TextView settings = pill("服务器地址", false);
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

        // 右上角齿轮：半透明，点开服务器设置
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
        s.setMediaPlaybackRequiresUserGesture(false);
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
                    fail("连不上后端服务", "地址：" + server
                            + "\n\n请确认电脑上的 web\\start.bat 已经启动，"
                            + "且模拟器与电脑网络互通（模拟器用 10.0.2.2，真机用电脑局域网 IP）。");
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
                        .setOnCancelListener(new DialogInterface.OnCancelListener() {
                            public void onCancel(DialogInterface d) {
                                result.cancel();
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
                        .setOnCancelListener(new DialogInterface.OnCancelListener() {
                            public void onCancel(DialogInterface d) {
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

    // --------------------------------------------------------------- 连接

    private void open(String base) {
        server = base;
        showOverlay("正在连接…", base, STATE_LOADING);
        web.loadUrl(base + "/");
    }

    private boolean alive(String base) {
        HttpURLConnection c = null;
        try {
            URL u = new URL(base + "/api/health");
            c = (HttpURLConnection) u.openConnection();
            c.setConnectTimeout(2000);
            c.setReadTimeout(2500);
            c.setRequestMethod("GET");
            if (c.getResponseCode() != 200) return false;
            InputStream in = c.getInputStream();
            byte[] buf = new byte[512];
            int n = in.read(buf);
            in.close();
            if (n <= 0) return false;
            String body = new String(buf, 0, n, "UTF-8");
            return body.contains("\"ok\"");
        } catch (Exception e) {
            return false;
        } finally {
            if (c != null) c.disconnect();
        }
    }

    private void autoDetect() {
        showOverlay("正在寻找后端服务…", join(PROBES, "\n"), STATE_LOADING);
        new Thread(new Runnable() {
            public void run() {
                String found = null;
                for (String p : PROBES) {
                    if (alive(p)) {
                        found = p;
                        break;
                    }
                }
                final String hit = found;
                runOnUiThread(new Runnable() {
                    public void run() {
                        if (hit != null) {
                            prefs.edit().putString(KEY_SERVER, hit).apply();
                            open(hit);
                        } else {
                            fail("没有找到后端服务",
                                    "依次试过：\n" + join(PROBES, "\n")
                                            + "\n\n先在电脑上运行 web\\start.bat，"
                                            + "再点「重试」。地址不同就点「服务器地址」手动填。");
                        }
                    }
                });
            }
        }).start();
    }

    private static String join(String[] arr, String sep) {
        StringBuilder sb = new StringBuilder();
        for (int i = 0; i < arr.length; i++) {
            if (i > 0) sb.append(sep);
            sb.append(arr[i]);
        }
        return sb.toString();
    }

    // ------------------------------------------------------------- overlay

    private void showOverlay(String title, String msg, int state) {
        overlay.setVisibility(View.VISIBLE);
        overlayTitle.setText(title);
        overlayMsg.setText(msg);
        boolean loading = state == STATE_LOADING;
        overlaySpinner.setVisibility(loading ? View.VISIBLE : View.GONE);
        overlayActions.setVisibility(loading ? View.GONE : View.VISIBLE);
    }

    private void hideOverlay() {
        overlay.setVisibility(View.GONE);
    }

    private void fail(String title, String msg) {
        showOverlay(title, msg, STATE_ERROR);
    }

    // ------------------------------------------------------------ settings

    private void showSettings() {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        int pad = dp(20);
        box.setPadding(pad, dp(6), pad, 0);

        TextView hint = new TextView(this);
        hint.setText("模拟器访问宿主机：http://10.0.2.2:8000\n"
                + "真机访问电脑：http://电脑局域网IP:8000\n"
                + "（服务端需以 --host 0.0.0.0 启动）");
        hint.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12.5f);
        hint.setTextColor(C_MUTED);
        hint.setLineSpacing(dp(3), 1f);
        box.addView(hint);

        final EditText input = new EditText(this);
        input.setInputType(InputType.TYPE_CLASS_TEXT | InputType.TYPE_TEXT_VARIATION_URI);
        input.setText(server != null && server.length() > 0 ? server : PROBES[0]);
        input.setSelection(input.getText().length());
        input.setTextColor(C_FG);
        input.setTextSize(TypedValue.COMPLEX_UNIT_SP, 15);
        LinearLayout.LayoutParams ilp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        ilp.topMargin = dp(12);
        box.addView(input, ilp);

        new AlertDialog.Builder(this)
                .setTitle("服务器地址")
                .setView(box)
                .setPositiveButton("保存并连接", new DialogInterface.OnClickListener() {
                    public void onClick(DialogInterface d, int w) {
                        String v = normalize(input.getText().toString());
                        if (v.length() == 0) {
                            toast("地址不能为空");
                            return;
                        }
                        prefs.edit().putString(KEY_SERVER, v).apply();
                        open(v);
                    }
                })
                .setNeutralButton("重新加载", new DialogInterface.OnClickListener() {
                    public void onClick(DialogInterface d, int w) {
                        if (server != null && server.length() > 0) {
                            web.reload();
                        } else {
                            autoDetect();
                        }
                    }
                })
                .setNegativeButton("取消", null)
                .show();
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
