package local.guard.app;

import android.annotation.SuppressLint;
import android.app.Activity;
import android.content.pm.ApplicationInfo;
import android.content.res.Configuration;
import android.net.ConnectivityManager;
import android.net.LinkProperties;
import android.os.Bundle;
import android.view.View;
import android.view.Window;
import android.webkit.ValueCallback;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import java.io.BufferedReader;
import java.io.File;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.net.InetAddress;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

/** Runs the guard as a program of its own and shows its dashboard. */
@SuppressLint("SetJavaScriptEnabled")
public final class MainActivity extends Activity {
    // The guard outlives the screen, so these belong to the app and not to one screen.
    private static final ExecutorService work = Executors.newSingleThreadExecutor();
    private static Process guard;
    private static BufferedReader links;

    private WebView page;

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        WebView.setWebContentsDebuggingEnabled((getApplicationInfo().flags & ApplicationInfo.FLAG_DEBUGGABLE) != 0);
        boolean dark = (getResources().getConfiguration().uiMode & Configuration.UI_MODE_NIGHT_MASK) == Configuration.UI_MODE_NIGHT_YES;
        int ground = dark ? 0xff0e1614 : 0xffffffff;
        Window w = getWindow();
        w.setStatusBarColor(ground);
        w.setNavigationBarColor(dark ? ground : 0xff000000);
        if (!dark) w.getDecorView().setSystemUiVisibility(View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR);
        page = new WebView(this);
        page.setBackgroundColor(ground);
        WebSettings s = page.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setAllowFileAccess(false);
        s.setAllowContentAccess(false);
        page.setWebViewClient(new WebViewClient() {
            // Newer than the library this is compiled with, so without @Override.
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                return !"127.0.0.1".equals(request.getUrl().getHost()); // the page never leaves the guard
            }
        });
        setContentView(page);
        open();
    }

    @Override protected void onStart() {
        super.onStart();
        // Android may have ended the guard while the app was in the background.
        work.execute(new Runnable() {
            @Override public void run() {
                if (guard == null) return;
                if (!running()) open();
                else names();
            }
        });
    }

    @Override protected void onDestroy() {
        page.destroy();
        super.onDestroy();
    }

    @Override public void onBackPressed() {
        page.evaluateJavascript("!!(window.goBack && goBack())", new ValueCallback<String>() {
            @Override public void onReceiveValue(String done) {
                if (!"true".equals(done)) moveTaskToBack(true);
            }
        });
    }

    private static boolean running() {
        try {
            guard.exitValue();
            return false;
        } catch (IllegalThreadStateException e) {
            return true;
        }
    }

    /** Asks the guard for a link, which works once, and shows it. */
    private void open() {
        work.execute(new Runnable() {
            @Override public void run() {
                String link = null, problem = "";
                try {
                    link = link();
                } catch (IOException e) {
                    problem = String.valueOf(e.getMessage());
                }
                final String at = link, why = problem;
                runOnUiThread(new Runnable() {
                    @Override public void run() {
                        if (isDestroyed()) return;
                        if (at != null) page.loadUrl(at);
                        else page.loadData("The guard could not start on this phone. " + why.replaceAll("[<>&#%]", " "), "text/plain", "utf-8");
                    }
                });
            }
        });
    }

    private String link() throws IOException {
        if (guard != null && running()) {
            guard.getOutputStream().write('\n');
            guard.getOutputStream().flush();
        } else {
            // Android only runs programs that were installed with the app, from this folder.
            File program = new File(getApplicationInfo().nativeLibraryDir, "libcheckpost.so");
            ProcessBuilder b = new ProcessBuilder(program.getPath(), "practice", "--app", "--dir", new File(getFilesDir(), "practice").getPath());
            b.environment().put("HOME", getFilesDir().getPath());
            b.environment().put("TMPDIR", getCacheDir().getPath());
            guard = b.start();
            links = new BufferedReader(new InputStreamReader(guard.getInputStream(), "UTF-8"));
            drain(guard.getErrorStream());
            names();
        }
        String line = links.readLine();
        if (line == null) throw new IOException("It ended with code " + code() + ". " + said);
        return line;
    }

    /** Tells the guard which name servers the phone uses. Android keeps them in no file. */
    private void names() {
        StringBuilder line = new StringBuilder("dns");
        ConnectivityManager net = (ConnectivityManager) getSystemService(CONNECTIVITY_SERVICE);
        LinkProperties at = net == null ? null : net.getLinkProperties(net.getActiveNetwork());
        if (at != null) for (InetAddress a : at.getDnsServers()) line.append(' ').append(a.getHostAddress());
        try {
            guard.getOutputStream().write(line.append('\n').toString().getBytes("UTF-8"));
            guard.getOutputStream().flush();
        } catch (IOException e) {
            // the guard ended, and opening it again asks once more
        }
    }

    private static String code() {
        try {
            return String.valueOf(guard.waitFor());
        } catch (InterruptedException e) {
            return "unknown";
        }
    }

    private static volatile String said = "";

    private static void drain(final InputStream in) {
        said = "";
        new Thread() {
            @Override public void run() {
                try {
                    BufferedReader r = new BufferedReader(new InputStreamReader(in, "UTF-8"));
                    for (String l; (l = r.readLine()) != null;) {
                        said = l;
                        android.util.Log.i("checkpost", l);
                    }
                } catch (IOException e) {
                    // the guard ended
                }
            }
        }.start();
    }
}
