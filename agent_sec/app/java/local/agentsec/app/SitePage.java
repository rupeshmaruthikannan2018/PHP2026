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
import java.util.LinkedHashSet;
import java.util.Set;
import java.util.regex.Pattern;
import org.json.JSONArray;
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

    boolean busy() {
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
        String run = ("hold".equals(command.optString("cmd")) ? app.hold + "\n" : "") + app.extractor + "\n;(() => { const c = " + command + ", k = " + JSONObject.quote(slot) + ";"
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
        @Override public boolean onRenderProcessGone(WebView view, RenderProcessGoneDetail detail) {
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
            if (app.guard.on && !app.guard.rest) evaluateJavascript(app.hold, null); // before most of the page's own scripts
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
        private static final Pattern DANGER = Pattern.compile("\\b(delete|remove|clear|erase|cancel|empty) (all|every\\w*|(your|the|this) (entire |whole )?account)\\b", Pattern.CASE_INSENSITIVE);
        private static final Pattern WIDE = Pattern.compile("\\b(all|every\\w*|empty|clear|account)\\b", Pattern.CASE_INSENSITIVE);
        private static final Pattern COSTS = Pattern.compile("\\b(buy|pay|paid|purchase|subscribe|charged?|order|upgrade|premium|donate)\\b|[\u20b9$\u20ac\u00a3]", Pattern.CASE_INSENSITIVE);
        private static final Pattern FAMILY = Pattern.compile("cart|basket|bag|checkout|secure|orders?|my|accounts?|m");
        // Addresses that change something when they are merely opened. The same text as in drivers/base.py, where it is explained.
        private static final Pattern ACTS = Pattern.compile("^[^?#]*/(?:add|remove|delete|destroy|buy|purchase|cancel|unsubscribe|subscribe|vote|logout|signout)(?:[-_A-Z][^/?.#]*)?(?:\\?.|/[^/?#]*[0-9])"
            + "|[?&](?:(?:action|do|op|cmd)=(?:add|remove|delete|buy|cancel)|(?:add|remove|delete)[-_](?:to[-_]cart|item|cart)[^=&]*=.)");
        private static final Pattern ALIVE = Pattern.compile("^[^?#]*/(?:ping|heart-?beat|keep-?alive|presence)(?:/[a-z]+){0,2}(?:/[0-9a-f-]+)*/?(?:[?].*)?$");
        volatile boolean on;
        volatile boolean open;
        volatile boolean rest; // the page is the person's while the agent is paused
        volatile String about = ""; // the control whose approved action is being sent
        private volatile String host = ""; // without "www."
        private volatile boolean secure;
        private final Set<String> loading = Collections.synchronizedSet(new LinkedHashSet<String>()); // addresses the person allowed for this run
        private final Set<String> blocked = Collections.synchronizedSet(new LinkedHashSet<String>());
        private final Set<String> dialogs = Collections.synchronizedSet(new LinkedHashSet<String>());

        void start(Uri site) {
            host = bare(site);
            secure = "https".equals(site.getScheme());
            open = rest = false;
            loading.clear();
            notes();
            on = true;
        }

        private static String bare(Uri u) {
            String h = String.valueOf(u.getHost()).toLowerCase(java.util.Locale.ROOT);
            return h.startsWith("www.") ? h.substring(4) : h;
        }

        boolean works() {
            return on && !rest;
        }

        /** Pages stay on the site itself, or on the known parts of a shop such as cart.shop.com. Sites do move between shop.com and www.shop.com. */
        boolean outside(Uri to) {
            String name = bare(to);
            boolean part = host.matches(".*[a-z].*") && host.contains(".") && name.endsWith("." + host) && FAMILY.matcher(name.substring(0, name.length() - host.length() - 1)).matches();
            return on && !rest && !((name.equals(host) || part) && (!secure || "https".equals(to.getScheme())));
        }

        /** An address below the site's name, such as api.shop.com, may take an approved change. */
        private boolean related(Uri to) {
            boolean below = host.matches(".*[a-z].*") && host.contains(".") && bare(to).endsWith("." + host) && (!secure || "https".equals(to.getScheme()));
            return below || !outside(to);
        }

        static String plain(Uri u) {
            return u.getScheme() + "://" + u.getEncodedAuthority() + u.getEncodedPath();
        }

        void allow(JSONArray urls) {
            for (int i = 0; i < urls.length(); i++) loading.add(urls.optString(i));
        }

        /** "Are you sure?" is part of the action that was approved, unless it speaks of much more. Otherwise the answer is Cancel. */
        boolean agrees(String question) {
            boolean more = (DANGER.matcher(question).find() && !WIDE.matcher(about).find()) || (COSTS.matcher(question).find() && !COSTS.matcher(about).find());
            if (open && !more) return true;
            dialogs.add(question);
            return false;
        }

        /** What was refused since the last call. */
        JSONObject notes() {
            JSONArray stopped = new JSONArray();
            synchronized (blocked) {
                for (String s : blocked) stopped.put(new JSONArray(java.util.Arrays.asList(s.split(" ", 2))));
                blocked.clear();
            }
            JSONArray asked = new JSONArray();
            synchronized (dialogs) {
                for (String s : dialogs) asked.put(s);
                dialogs.clear();
            }
            try {
                return new JSONObject().put("blocked", stopped).put("dialogs", asked);
            } catch (org.json.JSONException e) {
                throw new IllegalStateException(e);
            }
        }

        WebResourceResponse check(WebResourceRequest r) {
            if (!on || rest) return null;
            String method = r.getMethod().toUpperCase();
            boolean reads = method.equals("GET") || method.equals("HEAD") || method.equals("OPTIONS") || method.equals("QUERY");
            Uri to = r.getUrl();
            boolean page = r.isForMainFrame();
            boolean acts = reads && !open && !(page ? outside(to) : !related(to)) && ACTS.matcher(to.toString()).find();
            if (reads ? !(page && outside(to)) && !acts : (open && (page ? !outside(to) : related(to))) || (!page && (loading.contains(plain(to)) || method.equals("POST") && related(to) && ALIVE.matcher(to.toString()).find()))) return null;
            if (!page && blocked.size() < 200) blocked.add(method + " " + plain(to));
            return new WebResourceResponse("text/plain", "utf-8", 403, "Blocked", Collections.<String, String>emptyMap(), new ByteArrayInputStream(new byte[0]));
        }
    }
}
