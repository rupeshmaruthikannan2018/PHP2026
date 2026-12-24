package local.agentsec.app;

import android.annotation.SuppressLint;
import android.content.ActivityNotFoundException;
import android.content.Intent;
import android.graphics.Bitmap;
import android.net.Uri;
import android.webkit.RenderProcessGoneDetail;
import android.webkit.ValueCallback;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import java.io.ByteArrayInputStream;
import java.util.Collections;
import org.json.JSONObject;

/**
 * A website page. It gets no bridge into the app: the app can run commands in it, but it cannot call the app.
 * While the agent works, nothing but plain reading leaves it unless an approved action opened the way.
 */
@SuppressLint({"SetJavaScriptEnabled", "ViewConstructor"})
final class SitePage extends WebView {
    interface Reply {
        void done(String error, Object result);
    }

    private static final long PATIENCE = 100_000;
    private final MainActivity app;
    private volatile long loading; // when the current page load began, or 0
    private volatile boolean blocked; // the last page load was a write that was not allowed
    volatile boolean posted; // the page is the answer to a form, so its address may not open by itself
    private int calls;

    SitePage(MainActivity app) {
        super(app);
        this.app = app;
        WebSettings s = getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setUseWideViewPort(true);
        s.setLoadWithOverviewMode(true);
        s.setBuiltInZoomControls(true);
        s.setDisplayZoomControls(false);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        setWebViewClient(new Client());
    }

    void open(String url) {
        blocked = false;
        loading = System.currentTimeMillis();
        loadUrl(url);
    }

    private boolean busy() {
        return loading != 0 && System.currentTimeMillis() - loading < 20_000;
    }

    /** One extractor command. Its answer comes back through a poll, because the page must never hold a way into the app. */
    void command(JSONObject command, final Reply reply) throws Exception {
        if (blocked) {
            reply.done("that page load was blocked", null);
            return;
        }
        if (busy()) {
            if ("ready".equals(command.optString("cmd"))) reply.done(null, new JSONObject().put("state", "loading").put("url", String.valueOf(getUrl())));
            else reply.done("the page is still loading", null);
            return;
        }
        final String slot = "__agentsec" + ++calls + "_" + Long.toHexString(app.random.nextLong());
        String run = app.extractor + "\n;(() => { const c = " + command + ", k = " + JSONObject.quote(slot) + ";"
            + "const keep = (v) => Object.defineProperty(globalThis, k, { value: v, configurable: true });"
            + "keep(''); Promise.resolve().then(() => globalThis.__agentsec(c)).then((r) => keep(JSON.stringify({ ok: r })), (e) => keep(JSON.stringify({ error: String(e && e.message || e) }))); })()";
        evaluateJavascript(run, null);
        poll(slot, System.currentTimeMillis() + PATIENCE, reply);
    }

    private void poll(final String slot, final long end, final Reply reply) {
        String q = JSONObject.quote(slot);
        evaluateJavascript("(() => { const v = globalThis[" + q + "]; if (v) delete globalThis[" + q + "]; return typeof v === 'string' ? v : null; })()", new ValueCallback<String>() {
            @Override public void onReceiveValue(String raw) {
                try {
                    if (raw == null || raw.equals("null")) reply.done("the page changed while it was read", null);
                    else if (!raw.equals("\"\"")) {
                        JSONObject out = new JSONObject((String) new org.json.JSONTokener(raw).nextValue());
                        reply.done(out.has("error") ? out.getString("error") : null, out.opt("ok"));
                    } else if (System.currentTimeMillis() > end) reply.done("the page did not answer", null);
                    else postDelayed(new Runnable() {
                        @Override public void run() {
                            poll(slot, end, reply);
                        }
                    }, 40);
                } catch (Exception e) {
                    reply.done("the page could not be read", null);
                }
            }
        });
    }

    private final class Client extends WebViewClient {
        /** Newer than the android.jar this is compiled with, so it has no @Override. */
        public boolean onRenderProcessGone(WebView view, RenderProcessGoneDetail detail) {
            app.startAgain();
            return true;
        }

        public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
            Uri to = request.getUrl();
            String scheme = String.valueOf(to.getScheme());
            if (scheme.equals("http") || scheme.equals("https")) return app.guard.outside(to);
            boolean known = scheme.equals("tel") || scheme.equals("mailto") || scheme.equals("upi") || scheme.equals("market");
            if (known && !app.guard.on && request.hasGesture()) {
                try {
                    app.startActivity(new Intent(Intent.ACTION_VIEW, to));
                } catch (ActivityNotFoundException e) {
                    app.toast("No app can open that link");
                }
            }
            return true;
        }

        @Override public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
            WebResourceResponse no = app.guard.check(request);
            if (request.isForMainFrame()) {
                blocked = no != null;
                posted = !request.getMethod().equalsIgnoreCase("GET");
                loading = System.currentTimeMillis();
            }
            return no;
        }

        @Override public void onPageStarted(WebView view, String url, Bitmap icon) {
            app.addressChanged(SitePage.this);
        }

        @Override public void onPageFinished(WebView view, String url) {
            loading = 0;
            app.addressChanged(SitePage.this);
        }

        @Override public void doUpdateVisitedHistory(WebView view, String url, boolean reload) {
            app.addressChanged(SitePage.this);
        }
    }

    /** The write block. It is off while no agent runs, so that the person can use the browser as usual. */
    static final class Guard {
        volatile boolean on;
        volatile boolean open;
        volatile String host = "";

        boolean outside(Uri to) {
            return on && !host.equalsIgnoreCase(String.valueOf(to.getHost()));
        }

        WebResourceResponse check(WebResourceRequest r) {
            if (!on) return null;
            String method = r.getMethod().toUpperCase();
            boolean reads = method.equals("GET") || method.equals("HEAD") || method.equals("OPTIONS");
            boolean outside = outside(r.getUrl());
            if (reads ? !(r.isForMainFrame() && outside) : open && !outside) return null;
            return new WebResourceResponse("text/plain", "utf-8", 403, "Blocked", Collections.<String, String>emptyMap(), new ByteArrayInputStream(new byte[0]));
        }
    }
}
