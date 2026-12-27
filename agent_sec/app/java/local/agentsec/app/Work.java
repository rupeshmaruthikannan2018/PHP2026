package local.agentsec.app;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.IBinder;
import android.os.PowerManager;

/** Keeps a running task alive while the person uses other apps, and tells them when they are needed. */
public final class Work extends Service {
    private static final int WORKING = 1;
    private static final int NEWS = 2;
    private static final long LONGEST = 30 * 60_000L;
    private PowerManager.WakeLock awake;

    static void start(Context c, String text) {
        try {
            c.startForegroundService(new Intent(c, Work.class).putExtra("text", text));
        } catch (RuntimeException e) {
            // Android refuses this when the app is not in front any more. The task goes on without it for as long as Android lets it.
        }
    }

    static void step(Context c, String text) {
        if (running) manager(c).notify(WORKING, note(c, "Working on your task", text, false));
    }

    static void stop(Context c) {
        c.stopService(new Intent(c, Work.class));
    }

    /** A question or a result, with a sound. */
    static void tell(Context c, String title, String text) {
        manager(c).notify(NEWS, note(c, title, text, true));
    }

    static void quiet(Context c) {
        manager(c).cancel(NEWS);
    }

    private static volatile boolean running;

    private static NotificationManager manager(Context c) {
        NotificationManager m = (NotificationManager) c.getSystemService(NOTIFICATION_SERVICE);
        m.createNotificationChannel(new NotificationChannel("working", "While a task runs", NotificationManager.IMPORTANCE_LOW));
        m.createNotificationChannel(new NotificationChannel("news", "Questions and results", NotificationManager.IMPORTANCE_HIGH));
        return m;
    }

    private static Notification note(Context c, String title, String text, boolean news) {
        Intent open = new Intent(c, MainActivity.class).addFlags(Intent.FLAG_ACTIVITY_NEW_TASK | Intent.FLAG_ACTIVITY_SINGLE_TOP);
        return new Notification.Builder(c, news ? "news" : "working")
            .setSmallIcon(news ? android.R.drawable.stat_notify_chat : android.R.drawable.stat_notify_sync)
            .setContentTitle(title).setContentText(text).setStyle(new Notification.BigTextStyle().bigText(text))
            .setContentIntent(PendingIntent.getActivity(c, 0, open, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT))
            .setVisibility(Notification.VISIBILITY_PRIVATE) // the lock screen shows no details
            .setOnlyAlertOnce(!news).setOngoing(!news).setAutoCancel(news).build();
    }

    @Override public int onStartCommand(Intent intent, int flags, int id) {
        String text = intent == null ? "" : intent.getStringExtra("text");
        Notification n = note(this, "Working on your task", text, false);
        manager(this);
        if (Build.VERSION.SDK_INT >= 29) startForeground(WORKING, n, ServiceInfo.FOREGROUND_SERVICE_TYPE_DATA_SYNC);
        else startForeground(WORKING, n);
        running = true;
        if (awake == null) {
            awake = ((PowerManager) getSystemService(POWER_SERVICE)).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "agentsec:task");
            awake.setReferenceCounted(false);
        }
        awake.acquire(LONGEST);
        return START_NOT_STICKY;
    }

    /** The person swiped the app away, which ends the task. */
    @Override public void onTaskRemoved(Intent root) {
        stopSelf();
    }

    @Override public void onDestroy() {
        running = false;
        if (awake != null && awake.isHeld()) awake.release();
        super.onDestroy();
    }

    @Override public IBinder onBind(Intent intent) {
        return null;
    }
}
