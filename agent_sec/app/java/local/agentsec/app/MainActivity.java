package local.agentsec.app;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.DownloadManager;
import android.content.ContentValues;
import android.content.Intent;
import android.content.pm.ApplicationInfo;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.text.Editable;
import android.text.TextWatcher;
import android.util.Base64;
import android.util.SparseArray;
import android.view.KeyEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowManager;
import android.view.inputmethod.EditorInfo;
import android.view.inputmethod.InputMethodManager;
import android.webkit.CookieManager;
import android.webkit.DownloadListener;
import android.webkit.JavascriptInterface;
import android.webkit.JsPromptResult;
import android.webkit.JsResult;
import android.webkit.MimeTypeMap;
import android.webkit.RenderProcessGoneDetail;
import android.webkit.ServiceWorkerClient;
import android.webkit.ServiceWorkerController;
import android.webkit.URLUtil;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Button;
import android.widget.EditText;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;
import java.io.ByteArrayOutputStream;
import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.SocketTimeoutException;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.security.SecureRandom;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import org.json.JSONObject;

/** The website on top, the agent's panel below. The agent itself is Python in the panel's web worker. */
@SuppressLint("SetJavaScriptEnabled")
public final class MainActivity extends Activity {
    private static final String HOME = "https://app.agentsec.invalid/"; // answered from the app's own files, never from the network
    private static final String MODELS = "https://integrate.api.nvidia.com/v1";
    private static final int PICK = 1;

    final SitePage.Guard guard = new SitePage.Guard();
    final SecureRandom random = new SecureRandom();
    String extractor = "";

    private final ExecutorService background = Executors.newCachedThreadPool();
    private final SparseArray<SitePage> tabs = new SparseArray<SitePage>();
    private int lastTab = 1;
    private Secrets secrets;
    private SitePage site;
    private WebView panel;
    private FrameLayout pages;
    private static final String LOCAL = "(localhost|\\d+\\.\\d+\\.\\d+\\.\\d+)(:\\d+)?(/.*)?";
    private Button reload;
    private boolean typed; // an address was typed and is not open yet
    private EditText address;
    private Button toggle;
    private String size = "half";
    private ValueCallback<Uri[]> picking;

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        secrets = new Secrets(this);
        WebView.setWebContentsDebuggingEnabled((getApplicationInfo().flags & ApplicationInfo.FLAG_DEBUGGABLE) != 0);
        try {
            extractor = new String(asset("extractor.js"), StandardCharsets.UTF_8);
        } catch (IOException e) {
            throw new IllegalStateException(e);
        }
        // Requests that a site's service worker makes do not pass through its page.
        ServiceWorkerController.getInstance().setServiceWorkerClient(new ServiceWorkerClient() {
            @Override public WebResourceResponse shouldInterceptRequest(WebResourceRequest request) {
                return guard.check(request);
            }
        });
        build();
        String last = getPreferences(MODE_PRIVATE).getString("last", "");
        Intent intent = getIntent();
        if (intent != null && intent.getDataString() != null) last = intent.getDataString();
        if (!last.isEmpty()) site.open(last);
        panel.loadUrl(HOME + "panel.html");
    }

    // ---------------------------------------------------------------- screen

    private int dp(int n) {
        return Math.round(n * getResources().getDisplayMetrics().density);
    }

    private Button button(String text, String about, View.OnClickListener click) {
        Button b = new Button(this, null, android.R.attr.borderlessButtonStyle);
        b.setText(text);
        b.setAllCaps(false);
        b.setContentDescription(about);
        b.setMinWidth(0);
        b.setMinimumWidth(0);
        b.setPadding(dp(14), 0, dp(14), 0);
        b.setOnClickListener(click);
        return b;
    }

    private void build() {
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(0xfffbfaf7);

        LinearLayout bar = new LinearLayout(this);
        bar.setGravity(android.view.Gravity.CENTER_VERTICAL);
        bar.addView(button("\u2039", "Back", new View.OnClickListener() {
            @Override public void onClick(View v) {
                back();
            }
        }));
        address = new EditText(this);
        address.setSingleLine(true);
        address.setTextSize(15);
        address.setHint("Type a website address");
        address.setInputType(EditorInfo.TYPE_CLASS_TEXT | EditorInfo.TYPE_TEXT_VARIATION_URI);
        address.setImeOptions(EditorInfo.IME_ACTION_GO);
        address.setSelectAllOnFocus(true);
        address.setOnEditorActionListener(new TextView.OnEditorActionListener() {
            @Override public boolean onEditorAction(TextView v, int action, KeyEvent event) {
                go(address.getText().toString());
                return true;
            }
        });
        address.addTextChangedListener(new TextWatcher() {
            @Override public void beforeTextChanged(CharSequence s, int start, int count, int after) {}

            @Override public void onTextChanged(CharSequence s, int start, int before, int count) {}

            @Override public void afterTextChanged(Editable s) {
                typed(address.hasFocus() && !s.toString().trim().isEmpty());
            }
        });
        // Tapping the panel after typing an address means "open it" too. A search waits for Go.
        address.setOnFocusChangeListener(new View.OnFocusChangeListener() {
            @Override public void onFocusChange(View v, boolean has) {
                if (!has && typed && !guard.on && isAddress(address.getText().toString().trim())) go(address.getText().toString());
            }
        });
        bar.addView(address, new LinearLayout.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        reload = button("\u21bb", "Load the page again", new View.OnClickListener() {
            @Override public void onClick(View v) {
                if (typed) go(address.getText().toString());
                else if (!busy()) site.reload();
            }
        });
        bar.addView(reload);
        toggle = button("Agent \u25be", "Make the agent panel smaller or larger", new View.OnClickListener() {
            @Override public void onClick(View v) {
                resize(size.equals("half") ? "small" : size.equals("small") ? "full" : "half");
            }
        });
        bar.addView(toggle);
        root.addView(bar);

        pages = new FrameLayout(this);
        site = addTab(1);
        root.addView(pages, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1));

        View line = new View(this);
        line.setBackgroundColor(0xffdcd9d0);
        root.addView(line, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(1)));

        panel = new WebView(this);
        WebSettings s = panel.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        panel.setWebViewClient(new PanelClient());
        panel.addJavascriptInterface(new Bridge(), "Native"); // only this view, which can load nothing but the app's own files
        root.addView(panel, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1));
        setContentView(root);
    }

    private SitePage addTab(int id) {
        SitePage page = new SitePage(this);
        page.setWebChromeClient(new WebChromeClient() {
            /** While the agent works, the person's yes or no in the panel also answers the site's own dialogs. */
            @Override public boolean onJsConfirm(WebView view, String url, String question, JsResult answer) {
                if (!guard.on) return false;
                if (guard.agrees(question)) answer.confirm();
                else answer.cancel();
                return true;
            }

            @Override public boolean onJsPrompt(WebView view, String url, String question, String text, JsPromptResult answer) {
                if (guard.on) answer.cancel();
                return guard.on;
            }

            @Override public boolean onJsAlert(WebView view, String url, String text, JsResult answer) {
                if (guard.on) answer.confirm();
                return guard.on;
            }

            @Override public boolean onJsBeforeUnload(WebView view, String url, String text, JsResult answer) {
                if (guard.on) answer.confirm();
                return guard.on;
            }

            @Override public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> answer, FileChooserParams params) {
                if (picking != null) picking.onReceiveValue(null);
                picking = answer;
                try {
                    startActivityForResult(params.createIntent(), PICK);
                } catch (RuntimeException e) {
                    picking = null;
                    return false;
                }
                return true;
            }
        });
        page.setDownloadListener(new DownloadListener() {
            @Override public void onDownloadStart(String url, String agent, String disposition, String mime, long length) {
                if (!busy()) download(url, agent, disposition, mime);
            }
        });
        pages.addView(page, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        tabs.put(id, page);
        return page;
    }

    /** The person sees the page that is being used, above all the one that an approval is about. */
    private SitePage front(SitePage page) {
        if (pages.getChildAt(pages.getChildCount() - 1) != page) page.bringToFront();
        return page;
    }

    private void closeTab(int id) {
        SitePage page = tabs.get(id);
        if (page == null || page == site) return; // never the person's own page
        tabs.remove(id);
        pages.removeView(page);
        page.destroy();
    }

    /** small: a strip with the steps. half: both. full: only the panel. */
    private void resize(String to) {
        size = to;
        weight(pages, to.equals("full") ? 0 : to.equals("small") ? 4 : 1);
        weight(panel, 1);
        toggle.setText(to.equals("half") ? "Agent \u25be" : to.equals("small") ? "Agent \u25b4" : "Website \u25b4");
    }

    private static void weight(View v, float w) {
        LinearLayout.LayoutParams p = (LinearLayout.LayoutParams) v.getLayoutParams();
        p.weight = w;
        v.setLayoutParams(p);
    }

    private boolean busy() {
        if (guard.on) toast("The agent is working. Press Stop first.");
        return guard.on;
    }

    /** Android ended the web engine, most often because memory ran out. The agent then offers to check what was sent. */
    void startAgain() {
        if (isFinishing()) return;
        toast("The page ran out of memory, so the app started again");
        recreate();
    }

    void toast(String text) {
        Toast.makeText(this, text, Toast.LENGTH_SHORT).show();
    }

    /** While a typed address waits to be opened, the button beside it says Go instead of loading the page again. */
    private void typed(boolean now) {
        typed = now;
        reload.setText(now ? "Go" : "\u21bb");
        reload.setContentDescription(now ? "Open this address" : "Load the page again");
    }

    private static boolean isAddress(String text) {
        return text.matches("(?i)https?://.*") || text.matches(LOCAL) || !text.contains(" ") && text.matches("[^/]+(\\.[^/]+|:\\d+)(/.*)?");
    }

    private void go(String text) {
        text = text.trim();
        if (text.isEmpty() || busy()) return;
        typed(false);
        if (!text.matches("(?i)https?://.*")) {
            boolean local = text.matches(LOCAL);
            text = isAddress(text) ? (local ? "http://" : "https://") + text : "https://www.google.com/search?q=" + Uri.encode(text);
        }
        ((InputMethodManager) getSystemService(INPUT_METHOD_SERVICE)).hideSoftInputFromWindow(address.getWindowToken(), 0);
        address.clearFocus();
        site.open(text);
    }

    void addressChanged(SitePage page) {
        String url = page.getUrl();
        if (page != site || url == null) return;
        if (!address.hasFocus()) address.setText(url);
        if (url.startsWith("http") && !page.posted) getPreferences(MODE_PRIVATE).edit().putString("last", url).apply();
    }

    private void back() {
        if (busy()) return;
        if (size.equals("full")) resize("half");
        else if (site.canGoBack()) site.goBack();
        else moveTaskToBack(true);
    }

    @Override public void onBackPressed() {
        back();
    }

    @Override protected void onPause() {
        super.onPause();
        CookieManager.getInstance().flush();
    }

    @Override protected void onActivityResult(int request, int result, Intent data) {
        if (request != PICK || picking == null) return;
        picking.onReceiveValue(WebChromeClient.FileChooserParams.parseResult(result, data));
        picking = null;
    }

    private void download(String url, String agent, String disposition, String mime) {
        try {
            String name = URLUtil.guessFileName(url, disposition, mime);
            DownloadManager.Request r = new DownloadManager.Request(Uri.parse(url));
            r.setMimeType(mime);
            r.addRequestHeader("User-Agent", agent);
            String cookies = CookieManager.getInstance().getCookie(url);
            if (cookies != null) r.addRequestHeader("Cookie", cookies);
            r.setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED);
            if (Build.VERSION.SDK_INT >= 29) r.setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, name);
            else r.setDestinationInExternalFilesDir(this, Environment.DIRECTORY_DOWNLOADS, name);
            ((DownloadManager) getSystemService(DOWNLOAD_SERVICE)).enqueue(r);
            toast("Downloading " + name);
        } catch (RuntimeException e) {
            toast("That file could not be downloaded");
        }
    }

    // ----------------------------------------------------------------- panel

    private byte[] asset(String name) throws IOException {
        InputStream in = getAssets().open("web/" + name);
        try {
            return bytes(in);
        } finally {
            in.close();
        }
    }

    private static byte[] bytes(InputStream in) throws IOException {
        ByteArrayOutputStream out = new ByteArrayOutputStream();
        byte[] part = new byte[65536];
        for (int n; (n = in.read(part)) >= 0;) out.write(part, 0, n);
        return out.toByteArray();
    }

    private final class PanelClient extends WebViewClient {
        /** Newer than the android.jar this is compiled with, so it has no @Override. */
        public boolean onRenderProcessGone(WebView view, RenderProcessGoneDetail detail) {
            startAgain();
            return true;
        }

        public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
            return true; // the panel never goes anywhere
        }

        /** Everything the panel can load is in the app. It has no way to the network. */
        @Override public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
            String url = request.getUrl().toString();
            java.util.Map<String, String> none = java.util.Collections.emptyMap();
            if (url.startsWith("blob:")) return null;
            if (url.startsWith(HOME) && !url.contains("..")) {
                String name = request.getUrl().getPath().substring(1);
                try {
                    return new WebResourceResponse(type(name), name.matches(".*\\.(html|m?js|css|json)") ? "utf-8" : null, 200, "OK", none, getAssets().open("web/" + name));
                } catch (IOException e) {
                    // falls through to "not found"
                }
            }
            return new WebResourceResponse("text/plain", "utf-8", 404, "Not Found", none, new java.io.ByteArrayInputStream(new byte[0]));
        }

        private String type(String name) {
            if (name.endsWith(".html")) return "text/html";
            if (name.endsWith(".js") || name.endsWith(".mjs")) return "text/javascript";
            if (name.endsWith(".css")) return "text/css";
            if (name.endsWith(".json")) return "application/json";
            if (name.endsWith(".wasm")) return "application/wasm";
            return name.endsWith(".png") ? "image/png" : "application/octet-stream";
        }
    }

    private void answer(final int id, final String error, final Object result) {
        runOnUiThread(new Runnable() {
            @Override public void run() {
                panel.evaluateJavascript("__fromApp(" + id + "," + (error == null ? "null" : JSONObject.quote(error)) + "," + (result == null ? "{}" : result) + ")", null);
            }
        });
    }

    private final class Bridge {
        @JavascriptInterface public void call(final int id, final String method, final String params) {
            boolean slow = method.equals("model") || method.equals("save_file") || method.equals("saved") || method.equals("set_key") || method.equals("keep_logins");
            Runnable work = new Runnable() {
                @Override public void run() {
                    try {
                        handle(id, method, new JSONObject(params));
                    } catch (Exception e) {
                        answer(id, e instanceof IllegalStateException ? e.getMessage() : e.getClass().getSimpleName(), null);
                    }
                }
            };
            if (slow) background.execute(work);
            else runOnUiThread(work);
        }
    }

    private SitePage tab(JSONObject p) {
        SitePage page = tabs.get(p.optInt("tab"));
        if (page == null || !guard.on) throw new IllegalStateException("that page is not part of this run");
        return page;
    }

    private void handle(final int id, String method, JSONObject p) throws Exception {
        JSONObject out = new JSONObject();
        if (method.equals("saved")) out.put("logins", secrets.get("logins")).put("has_key", !secrets.get("key").isEmpty());
        else if (method.equals("set_key")) secrets.put("key", p.getString("key"));
        else if (method.equals("keep_logins")) secrets.put("logins", p.getString("text"));
        else if (method.equals("save_file")) saveFile(p.getString("name"), Base64.decode(p.getString("data"), Base64.DEFAULT));
        else if (method.equals("model")) out = model(p);
        else if (method.equals("show")) resize(p.getString("size"));
        else if (method.equals("current")) out.put("id", 1).put("url", String.valueOf(site.getUrl())).put("loading", site.busy());
        else if (method.equals("open")) {
            String to = p.getString("url");
            if (guard.on || !to.matches("(?i)https?://.*")) throw new IllegalStateException("that page cannot be opened now");
            typed(false);
            site.open(to);
        } else if (method.equals("guard")) {
            Uri here = Uri.parse(String.valueOf(site.getUrl()));
            Uri wanted = Uri.parse(p.getString("origin"));
            if (here.getHost() == null || !here.getHost().equalsIgnoreCase(wanted.getHost())) throw new IllegalStateException("the page changed before the run started");
            guard.start(here);
            getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        } else if (method.equals("new_tab")) {
            if (!guard.on) throw new IllegalStateException("no run is going on");
            addTab(++lastTab);
            out.put("tab", lastTab);
        } else if (method.equals("close_tab")) closeTab(p.getInt("tab"));
        else if (method.equals("navigate")) {
            if (guard.outside(Uri.parse(p.getString("url")))) throw new IllegalStateException("that address is outside the website");
            front(tab(p)).open(p.getString("url"));
        } else if (method.equals("writes")) {
            guard.about = p.optString("about");
            guard.open = guard.on && p.getBoolean("allowed");
        } else if (method.equals("notes")) out = guard.notes();
        else if (method.equals("loading")) guard.allow(p.getJSONArray("urls"));
        else if (method.equals("release")) {
            for (int i = tabs.size() - 1; i >= 0; i--) closeTab(tabs.keyAt(i));
            guard.on = guard.open = false;
            getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        } else if (method.equals("call")) {
            JSONObject command = p.getJSONObject("command");
            SitePage page = tab(p);
            if (!"ready".equals(command.optString("cmd"))) front(page);
            page.command(command, new SitePage.Reply() {
                @Override public void done(String error, Object result) {
                    answer(id, error, result);
                }
            });
            return;
        } else throw new IllegalStateException("not supported here");
        answer(id, null, out);
    }

    /** One request to NVIDIA. The key is added here, so neither the panel nor the agent ever holds it. */
    private JSONObject model(JSONObject p) throws Exception {
        String path = p.getString("path");
        if (!path.equals("/models") && !path.equals("/chat/completions")) throw new IllegalStateException("unknown address");
        HttpURLConnection c = (HttpURLConnection) new URL(MODELS + path).openConnection();
        try {
            int wait = (int) (p.getDouble("timeout") * 1000);
            c.setConnectTimeout(Math.min(wait, 15_000));
            c.setReadTimeout(wait);
            c.setInstanceFollowRedirects(false);
            c.setRequestMethod(p.getString("method"));
            c.setRequestProperty("Authorization", "Bearer " + secrets.get("key"));
            c.setRequestProperty("Accept", "application/json");
            String body = p.optString("body");
            if (!body.isEmpty()) {
                c.setDoOutput(true);
                c.setRequestProperty("Content-Type", "application/json");
                OutputStream o = c.getOutputStream();
                o.write(body.getBytes(StandardCharsets.UTF_8));
                o.close();
            }
            int status = c.getResponseCode();
            return new JSONObject().put("status", status).put("body", status == 200 ? new String(bytes(c.getInputStream()), StandardCharsets.UTF_8) : "");
        } catch (SocketTimeoutException e) {
            throw new IllegalStateException("no answer in time");
        } catch (IOException e) {
            throw new IllegalStateException("no connection");
        } finally {
            c.disconnect();
        }
    }

    private void saveFile(final String name, byte[] data) throws IOException {
        OutputStream out;
        if (Build.VERSION.SDK_INT >= 29) {
            ContentValues v = new ContentValues();
            v.put("_display_name", name);
            String mime = MimeTypeMap.getSingleton().getMimeTypeFromExtension(MimeTypeMap.getFileExtensionFromUrl(name));
            v.put("mime_type", mime == null ? "application/octet-stream" : mime);
            Uri at = getContentResolver().insert(Uri.parse("content://media/external/downloads"), v);
            if (at == null) throw new IOException("no place for the file");
            out = getContentResolver().openOutputStream(at);
        } else out = new FileOutputStream(new File(getExternalFilesDir(Environment.DIRECTORY_DOWNLOADS), name));
        try {
            out.write(data);
        } finally {
            out.close();
        }
        runOnUiThread(new Runnable() {
            @Override public void run() {
                toast("Saved " + name + " in Downloads");
            }
        });
    }
}
