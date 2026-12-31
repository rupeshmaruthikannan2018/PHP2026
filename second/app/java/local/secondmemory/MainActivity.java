package local.secondmemory;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.app.KeyguardManager;
import android.content.Intent;
import android.content.pm.ApplicationInfo;
import android.net.Uri;
import android.os.Bundle;
import android.provider.CalendarContract;
import android.view.View;
import android.view.WindowManager;
import android.webkit.JavascriptInterface;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebResourceResponse;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import java.io.ByteArrayInputStream;
import java.io.IOException;
import java.io.OutputStream;
import java.nio.charset.StandardCharsets;
import java.util.Collections;
import java.util.TimeZone;

/** Shows the page. The memory itself is Python in the page's worker; this class only opens files and saves them. */
@SuppressLint("SetJavaScriptEnabled")
public final class MainActivity extends Activity {
    private static final String HOME = "https://second-memory.invalid/"; // answered from the app's own files
    private static final int PICK = 1;
    private static final int SAVE = 2;
    private static final int UNLOCK = 3;
    private static final String LOCK = "lock";

    private WebView page;
    private ValueCallback<Uri[]> picking;
    private int saving;
    private String unsaved;
    private String shared = "";
    private boolean open; // the owner has passed the screen lock
    private boolean asking;
    private boolean away; // a screen that this app opened itself is in front

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        WebView.setWebContentsDebuggingEnabled((getApplicationInfo().flags & ApplicationInfo.FLAG_DEBUGGABLE) != 0);
        if (state == null) keepShared(getIntent());
        page = new WebView(this);
        WebSettings s = page.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        page.setWebViewClient(new Files());
        page.setWebChromeClient(new WebChromeClient() {
            @Override public boolean onShowFileChooser(WebView view, ValueCallback<Uri[]> answer, FileChooserParams params) {
                if (picking != null) picking.onReceiveValue(null);
                picking = answer;
                Intent open = new Intent(Intent.ACTION_GET_CONTENT).addCategory(Intent.CATEGORY_OPENABLE).setType("*/*");
                try {
                    away = true;
                    startActivityForResult(open, PICK);
                } catch (RuntimeException e) {
                    picking = null;
                    return false;
                }
                return true;
            }
        });
        page.addJavascriptInterface(new Bridge(), "Phone"); // this view can load nothing but the app's own files
        page.setVisibility(locked() ? View.INVISIBLE : View.VISIBLE);
        hideFromRecents(locked());
        setContentView(page);
        page.loadUrl(HOME + "index.html");
    }

    @Override protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        keepShared(intent);
        page.evaluateJavascript("window.onShared && onShared()", null);
    }

    private void keepShared(Intent intent) {
        CharSequence text = intent == null || !Intent.ACTION_SEND.equals(intent.getAction()) ? null : intent.getCharSequenceExtra(Intent.EXTRA_TEXT);
        if (text != null) synchronized (this) {
            shared = text.toString();
        }
    }

    @Override public void onBackPressed() {
        page.evaluateJavascript("window.onBack ? (onBack(), true) : false", new ValueCallback<String>() {
            @Override public void onReceiveValue(String handled) {
                if (!"true".equals(handled)) moveTaskToBack(true);
            }
        });
    }

    private boolean locked() {
        return getPreferences(MODE_PRIVATE).getBoolean(LOCK, false);
    }

    /** With the lock on, the list of recent apps and screenshots show nothing either. */
    private void hideFromRecents(boolean on) {
        if (on) getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        else getWindow().clearFlags(WindowManager.LayoutParams.FLAG_SECURE);
    }

    @Override protected void onResume() {
        super.onResume();
        away = false;
        if (!locked() || open || asking) return;
        page.setVisibility(View.INVISIBLE);
        KeyguardManager guard = (KeyguardManager) getSystemService(KEYGUARD_SERVICE);
        Intent ask = guard.createConfirmDeviceCredentialIntent("Second Memory", "Unlock to see your memory");
        if (ask == null) { // the owner took the screen lock off the phone, so there is nothing left to ask for
            open = true;
            page.setVisibility(View.VISIBLE);
            return;
        }
        asking = true;
        startActivityForResult(ask, UNLOCK);
    }

    @Override protected void onStop() {
        super.onStop();
        if (locked() && !asking && !away && !isChangingConfigurations()) {
            open = false;
            page.setVisibility(View.INVISIBLE);
        }
    }

    @Override protected void onDestroy() {
        page.destroy();
        super.onDestroy();
    }

    @Override protected void onActivityResult(int request, int result, Intent data) {
        if (request == UNLOCK) {
            asking = false;
            open = result == RESULT_OK;
            if (open) page.setVisibility(View.VISIBLE);
            else moveTaskToBack(true);
            return;
        }
        Uri file = result == RESULT_OK && data != null ? data.getData() : null;
        if (request == PICK && picking != null) {
            picking.onReceiveValue(file == null ? null : new Uri[] {file});
            picking = null;
        } else if (request == SAVE && unsaved != null) {
            boolean done = false;
            if (file != null) {
                try (OutputStream out = getContentResolver().openOutputStream(file)) {
                    out.write(unsaved.getBytes(StandardCharsets.UTF_8));
                    done = true;
                } catch (IOException | RuntimeException e) {
                    done = false;
                }
            }
            unsaved = null;
            page.evaluateJavascript("onSaved(" + saving + "," + done + ")", null);
        }
    }

    private final class Bridge {
        @JavascriptInterface public void save(final int id, final String name, final String text) {
            runOnUiThread(new Runnable() {
                @Override public void run() {
                    saving = id;
                    unsaved = text;
                    Intent ask = new Intent(Intent.ACTION_CREATE_DOCUMENT).addCategory(Intent.CATEGORY_OPENABLE)
                            .setType("application/octet-stream").putExtra(Intent.EXTRA_TITLE, name);
                    try {
                        away = true;
                        startActivityForResult(ask, SAVE);
                    } catch (RuntimeException e) {
                        unsaved = null;
                        page.evaluateJavascript("onSaved(" + id + ",false)", null);
                    }
                }
            });
        }

        /** Opens the calendar app with a new entry filled in. That needs no permission, because the owner saves it there. */
        @JavascriptInterface public boolean calendar(String title, String at, boolean hasTime, String repeat) {
            long begin = Long.parseLong(at);
            // A whole day is counted in UTC, whatever the time zone of the phone is.
            if (!hasTime) begin += TimeZone.getDefault().getOffset(begin);
            Intent ask = new Intent(Intent.ACTION_INSERT, CalendarContract.Events.CONTENT_URI)
                    .putExtra(CalendarContract.Events.TITLE, title)
                    .putExtra(CalendarContract.EXTRA_EVENT_BEGIN_TIME, begin)
                    .putExtra(CalendarContract.EXTRA_EVENT_END_TIME, begin + (hasTime ? 3600000L : 86400000L))
                    .putExtra(CalendarContract.EXTRA_EVENT_ALL_DAY, !hasTime);
            if (!repeat.isEmpty()) ask.putExtra(CalendarContract.Events.RRULE, repeat);
            try {
                startActivity(ask);
                return true;
            } catch (RuntimeException e) {
                return false;
            }
        }

        @JavascriptInterface public boolean locked() {
            return MainActivity.this.locked();
        }

        /** Turns the lock on or off. False if the phone has no screen lock to ask for. */
        @JavascriptInterface public boolean lock(final boolean on) {
            KeyguardManager guard = (KeyguardManager) getSystemService(KEYGUARD_SERVICE);
            if (on && !guard.isDeviceSecure()) return false;
            getPreferences(MODE_PRIVATE).edit().putBoolean(LOCK, on).apply();
            runOnUiThread(new Runnable() {
                @Override public void run() {
                    open = true;
                    hideFromRecents(on);
                }
            });
            return true;
        }

        /** Text that another app shared, once. */
        @JavascriptInterface public String shared() {
            synchronized (MainActivity.this) {
                String text = shared;
                shared = "";
                return text;
            }
        }

        @JavascriptInterface public void leave() {
            runOnUiThread(new Runnable() {
                @Override public void run() {
                    moveTaskToBack(true);
                }
            });
        }
    }

    /** Everything the page can load is in the app. */
    private final class Files extends WebViewClient {
        @Override public boolean shouldOverrideUrlLoading(WebView view, String url) {
            return true; // the page never goes anywhere
        }

        @Override public WebResourceResponse shouldInterceptRequest(WebView view, WebResourceRequest request) {
            String url = request.getUrl().toString();
            if (url.startsWith("blob:")) return null;
            if (url.startsWith(HOME) && !url.contains("..")) {
                String name = request.getUrl().getPath().substring(1);
                try {
                    String charset = name.matches(".*\\.(html|m?js|css|json)") ? "utf-8" : null;
                    return new WebResourceResponse(type(name), charset, 200, "OK", Collections.<String, String>emptyMap(), getAssets().open("web/" + name));
                } catch (IOException e) {
                    // falls through to "not found"
                }
            }
            return new WebResourceResponse("text/plain", "utf-8", 404, "Not Found", Collections.<String, String>emptyMap(), new ByteArrayInputStream(new byte[0]));
        }

        private String type(String name) {
            if (name.endsWith(".html")) return "text/html";
            if (name.endsWith("js")) return "text/javascript";
            if (name.endsWith(".css")) return "text/css";
            if (name.endsWith(".json")) return "application/json";
            return name.endsWith(".wasm") ? "application/wasm" : "application/octet-stream";
        }
    }
}
