package duo.speaker;

import android.app.*;
import android.content.*;
import android.content.pm.ServiceInfo;
import android.graphics.*;
import android.graphics.drawable.Icon;
import android.media.*;
import android.media.session.*;
import android.net.wifi.WifiManager;
import android.os.*;
import android.util.Log;
import java.io.*;
import java.net.*;
import java.util.concurrent.*;
import org.json.*;

/** Keeps the phone playing with the screen off. */
public class PlayerService extends Service {
    static volatile boolean running, visible;
    private static final long IDLE_MS = 5 * 60_000;
    static volatile String status = "";
    static volatile Runnable onChange;

    private Player player;
    private volatile Link link;
    private volatile boolean quit;
    private PowerManager.WakeLock wake;
    private WifiManager.WifiLock wifi;
    private AudioManager audio;
    private AudioFocusRequest focus;
    private volatile boolean lostFocus, laptopOn = true;
    private MediaSession session;
    private final ExecutorService io = Executors.newSingleThreadExecutor();
    private final Handler ui = new Handler(Looper.getMainLooper());
    // What the laptop is playing; touched on the main thread only.
    private JSONObject now;
    private Bitmap art;
    private String artId = "";

    static SharedPreferences prefs(Context c) { return c.getSharedPreferences("pair", MODE_PRIVATE); }

    @Override public IBinder onBind(Intent i) { return null; }

    @Override public void onCreate() {
        running = true;
        NotificationChannel ch = new NotificationChannel("play", "Playing", NotificationManager.IMPORTANCE_LOW);
        getSystemService(NotificationManager.class).createNotificationChannel(ch);
        session = new MediaSession(this, "DuoSpeaker");
        session.setCallback(new MediaSession.Callback() {
            @Override public void onPlay() { if (lostFocus) takeFocus(); control("play", 0); }
            @Override public void onPause() { control("pause", 0); }
            @Override public void onSkipToNext() { control("next", 0); }
            @Override public void onSkipToPrevious() { control("prev", 0); }
            @Override public void onSeekTo(long ms) { control("seek", ms / 1000.0); }
            @Override public void onCustomAction(String a, Bundle b) { stopSelf(); }
        });
        if (Build.VERSION.SDK_INT >= 29) startForeground(1, note("Connecting…"), ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK);
        else startForeground(1, note("Connecting…"));
        wake = getSystemService(PowerManager.class).newWakeLock(PowerManager.PARTIAL_WAKE_LOCK, "duo:play");
        wake.acquire();
        wifi = ((WifiManager) getApplicationContext().getSystemService(WIFI_SERVICE))
                .createWifiLock(WifiManager.WIFI_MODE_FULL_HIGH_PERF, "duo:play");
        wifi.acquire();
        audio = getSystemService(AudioManager.class);
        focus = new AudioFocusRequest.Builder(AudioManager.AUDIOFOCUS_GAIN)
                .setAudioAttributes(new AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA)
                        .setContentType(AudioAttributes.CONTENT_TYPE_MUSIC).build())
                .setOnAudioFocusChangeListener(this::focusChanged).build();
        player = new Player();
        player.start();
        takeFocus();
        new Thread(this::connectLoop, "link").start();
        new Thread(this::pingLoop, "ping").start();
    }

    @Override public int onStartCommand(Intent i, int flags, int id) {
        String a = i == null ? null : i.getAction();
        if ("stop".equals(a)) stopSelf();
        else if (a != null) control(a, 0);
        else if (lostFocus) takeFocus();
        return START_NOT_STICKY;
    }

    /** Swiping the app away closes it. */
    @Override public void onTaskRemoved(Intent i) { stopSelf(); }

    /** Leaves no process behind, unless the app was opened again meanwhile. */
    static void exitSoon() {
        new Handler(Looper.getMainLooper()).postDelayed(() -> {
            if (!visible && !running) android.os.Process.killProcess(android.os.Process.myPid());
        }, 800);
    }

    @Override public void onDestroy() {
        quit = true;
        running = false;
        player.quit();
        Link l = link;
        if (l != null) new Thread(l::close).start();
        audio.abandonAudioFocusRequest(focus);
        session.release();
        io.shutdown();
        wifi.release();
        wake.release();
        say("Not playing on this phone.");
        if (!visible) exitSoon();
    }

    // Calls and other media apps silence us; we come back when they finish.
    private void focusChanged(int change) {
        lostFocus = change == AudioManager.AUDIOFOCUS_LOSS;
        player.muted = change == AudioManager.AUDIOFOCUS_LOSS || change == AudioManager.AUDIOFOCUS_LOSS_TRANSIENT;
    }

    private void takeFocus() {
        boolean ok = audio.requestAudioFocus(focus) == AudioManager.AUDIOFOCUS_REQUEST_GRANTED;
        lostFocus = !ok;
        player.muted = !ok;
    }

    private void connectLoop() {
        SharedPreferences p = prefs(this);
        while (!quit) {
            String host = p.getString("host", ""), key = p.getString("key", "");
            int port = p.getInt("port", 8765);
            try (Link l = new Link(host, port, key)) {
                link = l;
                if (quit) return;
                l.send("{\"t\":\"hello\",\"kind\":\"app\"}");
                l.run(new Link.Handler() {
                    @Override public void audio(byte[] b) { if (b.length >= 24) player.audio(b); }
                    @Override public void text(String s) { message(s); }
                });
            } catch (Link.Refused e) {
                say("The laptop didn't accept this pairing. Scan its QR code again.");
                SystemClock.sleep(4000);
            } catch (IOException | RuntimeException e) {
                Log.i("DuoSpeaker", "link: " + e);
            } finally {
                link = null;
                player.disconnected();
                ui.post(() -> nowPlaying(null));
            }
            if (quit) return;
            if (!status.startsWith("The laptop didn't")) say("Waiting for the laptop…");
            String found = Link.find(port, key);
            if (found != null && !found.equals(host)) p.edit().putString("host", found).apply();
            SystemClock.sleep(800);
        }
    }

    private void message(String s) {
        try {
            JSONObject d = new JSONObject(s);
            switch (d.getString("t")) {
                case "pong": player.pong(d.getDouble("c"), d.getDouble("s")); break;
                case "state":
                    player.trim = d.getDouble("trim");
                    boolean on = d.optBoolean("on", true);
                    if (on && !laptopOn && lostFocus) takeFocus();
                    laptopOn = on;
                    break;
                case "media":
                    JSONObject n = d.optJSONObject("now");
                    ui.post(() -> nowPlaying(n));
                    break;
                default:
            }
        } catch (JSONException e) {
            Log.w("DuoSpeaker", "bad message", e);
        }
    }

    /** Sends a media button press to the laptop. */
    private void control(String cmd, double pos) {
        Link l = link;
        if (l == null || io.isShutdown()) return;
        io.execute(() -> {
            try { l.send(new JSONObject().put("t", "media").put("cmd", cmd).put("pos", pos).toString()); }
            catch (IOException | JSONException e) { Log.i("DuoSpeaker", "control: " + e); }
        });
    }

    private void nowPlaying(JSONObject n) {
        if (quit) return;
        now = n;
        if (n != null) {
            String id = n.optString("art");
            if (!id.equals(artId)) {
                artId = id;
                art = null;
                if (!id.isEmpty()) io.execute(() -> loadArt(id));
            }
            showSession();
            boolean playing = n.optBoolean("playing");
            long can = PlaybackState.ACTION_PLAY_PAUSE | (playing ? PlaybackState.ACTION_PAUSE : PlaybackState.ACTION_PLAY);
            if (n.optBoolean("next")) can |= PlaybackState.ACTION_SKIP_TO_NEXT;
            if (n.optBoolean("prev")) can |= PlaybackState.ACTION_SKIP_TO_PREVIOUS;
            if (n.optBoolean("seek")) can |= PlaybackState.ACTION_SEEK_TO;
            session.setPlaybackState(new PlaybackState.Builder().setActions(can)
                    .setState(playing ? PlaybackState.STATE_PLAYING : PlaybackState.STATE_PAUSED,
                            (long) (n.optDouble("pos") * 1000), playing ? 1 : 0)
                    .addCustomAction("stop", "Stop on this phone", R.drawable.ic_close).build());
        }
        session.setActive(n != null);
        post();
    }

    private void showSession() {
        MediaMetadata.Builder m = new MediaMetadata.Builder()
                .putString(MediaMetadata.METADATA_KEY_TITLE, now.optString("title"))
                .putString(MediaMetadata.METADATA_KEY_ARTIST, now.optString("artist"))
                .putString(MediaMetadata.METADATA_KEY_ALBUM, now.optString("album"));
        if (now.optBoolean("seek")) m.putLong(MediaMetadata.METADATA_KEY_DURATION, (long) (now.optDouble("dur") * 1000));
        if (art != null) m.putBitmap(MediaMetadata.METADATA_KEY_ALBUM_ART, art);
        session.setMetadata(m.build());
    }

    private void loadArt(String id) {
        SharedPreferences p = prefs(this);
        try {
            HttpURLConnection c = (HttpURLConnection) new URL("http://" + p.getString("host", "") + ":" + p.getInt("port", 8765)
                    + "/art?v=" + id + "&k=" + URLEncoder.encode(p.getString("key", ""), "UTF-8")).openConnection();
            c.setConnectTimeout(3000);
            c.setReadTimeout(5000);
            Bitmap b;
            try (InputStream in = c.getInputStream()) { b = BitmapFactory.decodeStream(in); } finally { c.disconnect(); }
            if (b == null) return;
            float shrink = Math.min(1, 512f / Math.max(b.getWidth(), b.getHeight()));
            Bitmap small = shrink == 1 ? b : Bitmap.createScaledBitmap(b, Math.max(1, (int) (b.getWidth() * shrink)),
                    Math.max(1, (int) (b.getHeight() * shrink)), true);
            ui.post(() -> { if (!quit && now != null && id.equals(artId)) { art = small; showSession(); post(); } });
        } catch (IOException e) { Log.i("DuoSpeaker", "cover: " + e); }
    }

    private void pingLoop() {
        Link last = null;
        for (int n = 0; !quit; n++) {
            if (visible) player.lastSound = SystemClock.elapsedRealtime();
            else if (SystemClock.elapsedRealtime() - player.lastSound > IDLE_MS) { stopSelf(); return; }  // silent too long
            Link l = link;
            if (l != last) { last = l; n = 0; }
            if (l != null) try {
                l.send("{\"t\":\"ping\",\"c\":" + Player.nowMs() + "}");
                if (n >= 20) report(l);
            } catch (IOException e) { l.close(); }
            SystemClock.sleep(n < 20 ? 60 : 700);
        }
    }

    private void report(Link l) throws IOException {
        String s = player.muted ? "Paused while another app uses the phone's sound."
                : System.currentTimeMillis() - player.lastMiss < 3000 ? "Sound is arriving late. Raise the buffer."
                : "Playing in sync with the laptop.";
        say(laptopOn ? s : "The laptop has DuoSpeaker switched off.");
        try {
            l.send(new JSONObject().put("t", "status").put("text", s).put("stats", new JSONObject()
                    .put("err", r(player.errMs)).put("spare", r(player.spareMs)).put("latency", r(player.latencyMs))
                    .put("rtt", r(player.rttMs)).put("misses", player.misses).put("jumps", player.jumps)).toString());
        } catch (JSONException e) { throw new IllegalStateException(e); }
    }

    private static double r(double v) { return Double.isNaN(v) ? -1 : Math.round(v * 10) / 10.0; }

    private void say(String s) {
        if (!s.equals(status)) {
            status = s;
            ui.post(this::post);
        }
        Runnable r = onChange;
        if (r != null) r.run();
    }

    private void post() {
        if (!quit) getSystemService(NotificationManager.class).notify(1, note(status));
    }

    private PendingIntent press(String action, int id) {
        return PendingIntent.getService(this, id, new Intent(this, PlayerService.class).setAction(action), PendingIntent.FLAG_IMMUTABLE);
    }

    private Notification.Action button(int icon, String label, String action, int id) {
        return new Notification.Action.Builder(Icon.createWithResource(this, icon), label, press(action, id)).build();
    }

    /** A media player while the laptop has something playing or paused, otherwise a plain status line. */
    private Notification note(String text) {
        PendingIntent open = PendingIntent.getActivity(this, 0, new Intent(this, MainActivity.class), PendingIntent.FLAG_IMMUTABLE);
        Notification.Builder b = new Notification.Builder(this, "play").setSmallIcon(R.drawable.ic_note)
                .setContentIntent(open).setOngoing(true).setOnlyAlertOnce(true).setVisibility(Notification.VISIBILITY_PUBLIC);
        if (now == null) return b.setContentTitle("DuoSpeaker").setContentText(text)
                .addAction(button(R.drawable.ic_close, "Stop", "stop", 1)).build();
        boolean playing = now.optBoolean("playing");
        return b.setContentTitle(now.optString("title")).setContentText(now.optString("artist")).setLargeIcon(art)
                .addAction(button(R.drawable.ic_prev, "Previous", "prev", 2))
                .addAction(playing ? button(R.drawable.ic_pause, "Pause", "pause", 3) : button(R.drawable.ic_play, "Play", "play", 4))
                .addAction(button(R.drawable.ic_next, "Next", "next", 5))
                .addAction(button(R.drawable.ic_close, "Stop on this phone", "stop", 1))
                .setStyle(new Notification.MediaStyle().setMediaSession(session.getSessionToken()).setShowActionsInCompactView(0, 1, 2))
                .build();
    }
}
