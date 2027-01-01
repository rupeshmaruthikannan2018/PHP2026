package local.agentsec.app;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.DownloadManager;
import android.app.PictureInPictureParams;
import android.content.ContentValues;
import android.content.Intent;
import android.content.pm.ApplicationInfo;
import android.content.pm.PackageManager;
import android.content.res.Configuration;
import android.graphics.drawable.GradientDrawable;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.Environment;
import android.text.Editable;
import android.text.TextWatcher;
import android.util.Base64;
import android.util.Rational;
import android.util.SparseArray;
import android.view.Gravity;
import android.view.KeyEvent;
import android.view.MotionEvent;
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
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import org.json.JSONObject;

/** The website, with the agent's panel as a card that floats over it. The agent itself is Python in the panel's web worker. */
@SuppressLint("SetJavaScriptEnabled")
public final class MainActivity extends Activity {
    private static final String HOME = "https://app.agentsec.invalid/"; // answered from the app's own files, never from the network
    private static final String MODELS = "https://integrate.api.nvidia.com/v1";
    private static final int PICK = 1;
    private static final int SMALL = 156; // height of the card while the agent works, in dp
    private static final String NOTIFY = "android.permission.POST_NOTIFICATIONS";

    final SitePage.Guard guard = new SitePage.Guard();
    final SecureRandom random = new SecureRandom();
    String extractor = "";
    String hold = "";

    private final ExecutorService background = Executors.newCachedThreadPool();
    private final SparseArray<SitePage> tabs = new SparseArray<SitePage>();
    private int lastTab = 1;
    private Secrets secrets;
    private SitePage site;
    private WebView panel;
    private FrameLayout pages;
    private FrameLayout root;
    private LinearLayout bar;
    private LinearLayout card;
    private TextView caption; // what the agent does, while the app is a little window over other apps
    private boolean working; // from the first word of a task to its report
    private boolean inFront;
    private boolean asking; // a question of Android itself is on the screen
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
            hold = new String(asset("hold.js"), StandardCharsets.UTF_8);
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
        String sent = shared(getIntent());
        if (!sent.isEmpty()) {
            last = sent;
            setIntent(new Intent(Intent.ACTION_MAIN)); // opened once, not again when the app starts over
        }
        if (!last.isEmpty()) site.open(last);
        whole();
        panel.loadUrl(HOME + "panel.html");
    }

    // ------------------------------------------------- pages from other apps

    private static final Pattern LINK = Pattern.compile("(?i)https?://[^\\s<>\"]+");

    /** The page that another app, such as Chrome, sent with Share. Only an address counts: the text beside it is never taken for a request. */
    private static String shared(Intent intent) {
        if (intent == null || (intent.getFlags() & Intent.FLAG_ACTIVITY_LAUNCHED_FROM_HISTORY) != 0) return "";
        CharSequence text = Intent.ACTION_SEND.equals(intent.getAction()) ? intent.getCharSequenceExtra(Intent.EXTRA_TEXT) : intent.getDataString();
        Matcher found = LINK.matcher(text == null ? "" : text);
        if (!found.find()) return "";
        boolean alone = found.group().length() == text.toString().trim().length();
        return alone ? found.group() : found.group().replaceAll("[.,;:!?)'\\]]+$", ""); // the end of the sentence around it
    }

    @Override protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        String url = shared(intent);
        if (url.isEmpty()) {
            if (Intent.ACTION_SEND.equals(intent.getAction())) toast("There is no website address in that");
            return;
        }
        setIntent(new Intent(Intent.ACTION_MAIN));
        if (working || guard.on) {
            toast("The agent is working. Share the page again when it is done.");
            return;
        }
        typed(false);
        address.clearFocus();
        site.open(url);
        resize("half");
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
        root = new FrameLayout(this);
        root.setBackgroundColor(0xfffbfaf7);
        LinearLayout body = new LinearLayout(this);
        body.setOrientation(LinearLayout.VERTICAL);

        bar = new LinearLayout(this);
        bar.setGravity(Gravity.CENTER_VERTICAL);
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
        body.addView(bar);

        pages = new FrameLayout(this);
        site = addTab(1);
        body.addView(pages, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1));
        root.addView(body, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

        card = new LinearLayout(this);
        card.setOrientation(LinearLayout.VERTICAL);
        GradientDrawable paper = new GradientDrawable();
        paper.setColor(0xfffbfaf7);
        paper.setCornerRadius(dp(16));
        paper.setStroke(dp(1), 0xffdcd9d0);
        card.setBackground(paper);
        card.setClipToOutline(true);
        card.setElevation(dp(10));
        card.addView(handle(), new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(24)));

        panel = new WebView(this);
        WebSettings s = panel.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        panel.setWebViewClient(new PanelClient());
        panel.addJavascriptInterface(new Bridge(), "Native"); // only this view, which can load nothing but the app's own files
        card.addView(panel, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1));
        FrameLayout.LayoutParams at = new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(SMALL), Gravity.BOTTOM);
        at.setMargins(dp(8), dp(8), dp(8), dp(8));
        root.addView(card, at);

        caption = new TextView(this);
        caption.setBackgroundColor(0xff1f5c4d);
        caption.setTextColor(0xffffffff);
        caption.setTextSize(13);
        caption.setMaxLines(3);
        caption.setPadding(dp(8), dp(6), dp(8), dp(6));
        caption.setVisibility(View.GONE);
        root.addView(caption, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT, Gravity.BOTTOM));

        // The keyboard and a turn of the phone change how much room there is.
        root.addOnLayoutChangeListener(new View.OnLayoutChangeListener() {
            @Override public void onLayoutChange(View v, int l, int t, int r, int b, int ol, int ot, int or, int ob) {
                if (b - t != ob - ot || r - l != or - ol) root.post(new Runnable() {
                    @Override public void run() {
                        arrange();
                    }
                });
            }
        });
        setContentView(root);
    }

    /** The top edge of the card: drag it to any height, or tap it to change the size. */
    private View handle() {
        FrameLayout edge = new FrameLayout(this);
        View line = new View(this);
        GradientDrawable shape = new GradientDrawable();
        shape.setColor(0xffa3a8b0);
        shape.setCornerRadius(dp(2));
        line.setBackground(shape);
        edge.addView(line, new FrameLayout.LayoutParams(dp(40), dp(4), Gravity.CENTER));
        edge.setContentDescription("Make the agent panel smaller or larger");
        edge.setOnClickListener(new View.OnClickListener() {
            @Override public void onClick(View v) {
                toggle.performClick();
            }
        });
        edge.setOnTouchListener(new View.OnTouchListener() {
            private float from;
            private int height;
            private boolean moved;

            @Override public boolean onTouch(View v, MotionEvent e) {
                if (e.getActionMasked() == MotionEvent.ACTION_DOWN) {
                    from = e.getRawY();
                    height = card.getHeight();
                    moved = false;
                } else if (e.getActionMasked() == MotionEvent.ACTION_MOVE) {
                    if (Math.abs(e.getRawY() - from) > dp(8)) moved = true;
                    if (moved) tall(Math.round(height + from - e.getRawY()));
                } else if (e.getActionMasked() == MotionEvent.ACTION_UP) {
                    if (moved) dragged = card.getLayoutParams().height;
                    else v.performClick();
                }
                return true;
            }
        });
        return edge;
    }

    private int dragged; // the height that the person gave the card, until the size changes for a reason

    private void tall(int height) {
        ViewGroup.LayoutParams p = card.getLayoutParams();
        height = Math.max(dp(SMALL), Math.min(height, root.getHeight() - dp(16)));
        if (p.height == height) return;
        p.height = height;
        card.setLayoutParams(p);
    }

    /** Puts everything where it belongs for the room there is. The website keeps its size, so that nothing on it moves while the agent works. */
    private void arrange() {
        if (isInPictureInPictureMode()) {
            int width = pages.getLayoutParams().width;
            if (width <= 0 || root.getWidth() == 0) return;
            float scale = (float) root.getWidth() / width;
            pages.setPivotX(0);
            pages.setPivotY(0);
            pages.setScaleX(scale);
            pages.setScaleY(scale);
            return;
        }
        int room = root.getHeight();
        tall(dragged > 0 ? dragged : size.equals("small") ? dp(SMALL) : size.equals("full") ? room : Math.max(room * 55 / 100, Math.min(room, dp(320))));
    }

    // ------------------------------------------------- a window over other apps

    /** The person goes to another app in the middle of a task: the website stays in sight as a little window, and the work goes on. */
    @Override protected void onUserLeaveHint() {
        super.onUserLeaveHint();
        if (!working || asking || !getPackageManager().hasSystemFeature(PackageManager.FEATURE_PICTURE_IN_PICTURE)) return;
        LinearLayout.LayoutParams fixed = new LinearLayout.LayoutParams(pages.getWidth(), pages.getHeight());
        fixed.bottomMargin = ((LinearLayout.LayoutParams) pages.getLayoutParams()).bottomMargin;
        pages.setLayoutParams(fixed);
        boolean small = false;
        try {
            small = enterPictureInPictureMode(new PictureInPictureParams.Builder().setAspectRatio(new Rational(3, 4)).build());
        } catch (RuntimeException e) {
            // switched off in the phone's settings: the notification is enough
        }
        if (!small) whole();
    }

    private void whole() {
        LinearLayout.LayoutParams p = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, 0, 1);
        p.bottomMargin = dp(SMALL + 8);
        pages.setLayoutParams(p);
        pages.setScaleX(1);
        pages.setScaleY(1);
    }

    @Override public void onPictureInPictureModeChanged(boolean small, Configuration to) {
        super.onPictureInPictureModeChanged(small, to);
        bar.setVisibility(small ? View.GONE : View.VISIBLE);
        card.setVisibility(small ? View.GONE : View.VISIBLE);
        caption.setVisibility(small ? View.VISIBLE : View.GONE);
        if (!small) whole();
        arrange();
    }

    /** What the panel tells about a task: "working" with each step, "asks" with a question, "ended" with the result. */
    private void task(String state, String text) {
        caption.setText(text);
        caption.setBackgroundColor(state.equals("asks") ? 0xff9b2f1f : 0xff1f5c4d);
        if (state.equals("working")) {
            Work.quiet(this);
            if (working) Work.step(this, text);
            else {
                working = true;
                Work.start(this, text);
                mayTell();
            }
        } else {
            if (state.equals("ended")) {
                working = false;
                Work.stop(this);
            }
            if (!inFront) Work.tell(this, state.equals("asks") ? "Your answer is needed" : "The task has ended", text);
        }
    }

    /** Newer Android versions ask the person before an app may notify them. Asked once, with the first task. */
    private void mayTell() {
        if (Build.VERSION.SDK_INT < 33 || checkSelfPermission(NOTIFY) == PackageManager.PERMISSION_GRANTED || getPreferences(MODE_PRIVATE).getBoolean("asked", false)) return;
        getPreferences(MODE_PRIVATE).edit().putBoolean("asked", true).apply();
        asking = true;
        requestPermissions(new String[] {NOTIFY}, 2);
    }

    @Override public void onRequestPermissionsResult(int request, String[] names, int[] answers) {
        asking = false;
    }

    @Override protected void onResume() {
        super.onResume();
        inFront = true;
        asking = false;
        Work.quiet(this);
    }

    @Override protected void onDestroy() {
        Work.stop(this); // the task lives in this window and ends with it
        super.onDestroy();
    }

    private SitePage addTab(int id) {
        SitePage page = new SitePage(this);
        page.setWebChromeClient(new WebChromeClient() {
            /** While the agent works, the person's yes or no in the panel also answers the site's own dialogs. */
            @Override public boolean onJsConfirm(WebView view, String url, String question, JsResult answer) {
                if (!guard.works()) return false;
                if (guard.agrees(question)) answer.confirm();
                else answer.cancel();
                return true;
            }

            @Override public boolean onJsPrompt(WebView view, String url, String question, String text, JsPromptResult answer) {
                if (guard.works()) answer.cancel();
                return guard.works();
            }

            @Override public boolean onJsAlert(WebView view, String url, String text, JsResult answer) {
                if (guard.works()) answer.confirm();
                return guard.works();
            }

            @Override public boolean onJsBeforeUnload(WebView view, String url, String text, JsResult answer) {
                if (guard.works()) answer.confirm();
                return guard.works();
            }

            @Override public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> answer, FileChooserParams params) {
                if (picking != null) picking.onReceiveValue(null);
                picking = answer;
                try {
                    asking = true;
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

    /** small: a strip with the last step. half: website and panel. full: only the panel. */
    private void resize(String to) {
        size = to;
        dragged = 0;
        arrange();
        toggle.setText(to.equals("half") ? "Agent \u25be" : to.equals("small") ? "Agent \u25b4" : "Website \u25b4");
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
        inFront = false;
        CookieManager.getInstance().flush();
    }

    @Override protected void onActivityResult(int request, int result, Intent data) {
        asking = false;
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
        @Override public boolean onRenderProcessGone(WebView view, RenderProcessGoneDetail detail) {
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
        else if (method.equals("task")) task(p.getString("state"), p.getString("text"));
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
        } else if (method.equals("rest")) {
            guard.open = false;
            guard.rest = guard.on && p.getBoolean("on");
        } else if (method.equals("notes")) out = guard.notes();
        else if (method.equals("loading")) guard.allow(p.getJSONArray("urls"));
        else if (method.equals("release")) {
            for (int i = tabs.size() - 1; i >= 0; i--) closeTab(tabs.keyAt(i));
            guard.on = guard.open = guard.rest = false;
            getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        } else if (method.equals("call")) {
            JSONObject command = p.getJSONObject("command");
            SitePage page = tab(p);
            if ("hold".equals(command.optString("cmd")) && command.has("on") && !command.getBoolean("on") && !guard.open && !guard.rest) throw new IllegalStateException("the user has not approved this action");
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
