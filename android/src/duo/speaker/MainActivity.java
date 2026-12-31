package duo.speaker;

import android.Manifest;
import android.app.*;
import android.content.*;
import android.graphics.Color;
import android.graphics.drawable.GradientDrawable;
import android.media.AudioManager;
import android.net.Uri;
import android.os.*;
import android.util.Log;
import android.view.*;
import android.webkit.*;
import android.widget.*;

/** Shows the laptop's control page and starts or stops playing on this phone. */
public class MainActivity extends Activity {
    private WebView web;
    private TextView status;
    private Button play;
    private LinearLayout root;
    private String shown = "";
    private boolean pageOk, asking;
    private long retryAt;
    private final Handler ui = new Handler(Looper.getMainLooper());

    @Override protected void onCreate(Bundle b) {
        super.onCreate(b);
        setVolumeControlStream(AudioManager.STREAM_MUSIC);
        int dp = (int) getResources().getDisplayMetrics().density;
        root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setFitsSystemWindows(true);
        root.setBackgroundColor(getColor(R.color.bg));
        web = new WebView(this);
        web.setBackgroundColor(Color.TRANSPARENT);
        web.getSettings().setJavaScriptEnabled(true);
        web.addJavascriptInterface(new Bridge(), "Duo");
        web.setWebViewClient(new WebViewClient() {
            @Override public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
                if ("https".equals(r.getUrl().getScheme()) && r.hasGesture())
                    try { startActivity(new Intent(Intent.ACTION_VIEW, r.getUrl())); } catch (ActivityNotFoundException ignored) { }
                return true;  // only the laptop's own page is shown in here
            }
            @Override public void onPageFinished(WebView v, String url) {
                pageOk = !shown.isEmpty();
                if (pageOk) web.setVisibility(View.VISIBLE);
                refresh();
            }
            @Override public void onReceivedError(WebView v, WebResourceRequest r, WebResourceError e) {
                if (r.isForMainFrame()) { web.setVisibility(View.INVISIBLE); shown = ""; pageOk = false;
                    retryAt = SystemClock.elapsedRealtime() + 3000; refresh(); }
            }
        });
        root.addView(web, new LinearLayout.LayoutParams(-1, 0, 1));
        status = new TextView(this);
        status.setTextColor(0xffa3adb5);
        status.setTextSize(15);
        status.setPadding(20 * dp, 12 * dp, 20 * dp, 10 * dp);
        root.addView(status);
        play = new Button(this);
        play.setAllCaps(false);
        play.setTextSize(16);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(-1, 54 * dp);
        lp.setMargins(20 * dp, 0, 20 * dp, 16 * dp);
        root.addView(play, lp);
        play.setOnClickListener(v -> toggle());
        setContentView(root);
        if (Build.VERSION.SDK_INT >= 33) requestPermissions(new String[]{Manifest.permission.POST_NOTIFICATIONS}, 1);
        if (!pair(getIntent()) && paired()) begin();
    }

    @Override protected void onNewIntent(Intent i) { super.onNewIntent(i); pair(i); }

    @Override protected void onResume() {
        super.onResume();
        web.onResume();
        PlayerService.onChange = () -> ui.post(this::refresh);
        refresh();
    }

    @Override protected void onPause() { super.onPause(); PlayerService.onChange = null; ui.removeCallbacks(again); web.onPause(); }

    @Override protected void onDestroy() { super.onDestroy(); web.destroy(); }

    private SharedPreferences prefs() { return PlayerService.prefs(this); }

    private boolean paired() { return !prefs().getString("key", "").isEmpty(); }

    /** Handles duospeaker://pair?h=&p=&k= links, which the laptop's QR page offers. */
    private boolean pair(Intent i) {
        Uri u = i == null ? null : i.getData();
        if (u == null || (i.getFlags() & Intent.FLAG_ACTIVITY_LAUNCHED_FROM_HISTORY) != 0) return false;
        String h = u.getQueryParameter("h"), k = u.getQueryParameter("k"), p = u.getQueryParameter("p");
        if (h == null || k == null || p == null || !h.matches("[0-9.]{7,15}") || !p.matches("[0-9]{1,5}")) return false;
        Runnable save = () -> {
            prefs().edit().putString("host", h).putInt("port", Integer.parseInt(p)).putString("key", k).commit();
            stopService(new Intent(this, PlayerService.class));
            ui.postDelayed(() -> { begin(); refresh(); }, 400);
        };
        if (!paired() || k.equals(prefs().getString("key", ""))) save.run();
        else new AlertDialog.Builder(this).setTitle("Pair with a different laptop?")
                .setMessage("This phone will play sound from " + h + " instead.")
                .setPositiveButton("Pair", (d, w) -> save.run()).setNegativeButton("Cancel", null).show();
        return true;
    }

    private void toggle() {
        if (PlayerService.running) stopService(new Intent(this, PlayerService.class)); else begin();
        ui.postDelayed(this::refresh, 200);
    }

    /** What the laptop's page may ask of the app. */
    private final class Bridge {
        @JavascriptInterface public boolean playing() { return PlayerService.running; }
        @JavascriptInterface public void toggle() { ui.post(MainActivity.this::toggle); }
        /** The phone's own Material You colours, as the page's CSS variables; empty before Android 12. */
        @JavascriptInterface public String theme() {
            if (Build.VERSION.SDK_INT < 31) return "";
            Object[] c = {"accent", android.R.color.system_accent1_200, "on", android.R.color.system_accent1_800,
                    "tonal", android.R.color.system_accent2_700, "card", android.R.color.system_neutral1_900,
                    "text", android.R.color.system_neutral1_100, "dim", android.R.color.system_neutral2_200,
                    "third", android.R.color.system_accent3_200, "onthird", android.R.color.system_accent3_800};
            org.json.JSONObject o = new org.json.JSONObject();
            try {
                for (int i = 0; i < c.length; i += 2)
                    o.put((String) c[i], String.format("#%06x", getColor((Integer) c[i + 1]) & 0xffffff));
            } catch (org.json.JSONException e) { return ""; }
            return o.toString();
        }
        @JavascriptInterface public boolean background() { return keep(); }
        @JavascriptInterface public void setBackground(boolean on) { choose(on); }
    }

    private void choose(boolean on) {
        Log.i("DuoSpeaker", "background playing allowed: " + on);
        prefs().edit().putBoolean("background", on).apply();
    }

    private boolean keep() { return prefs().getBoolean("background", false); }

    private void begin() {
        startForegroundService(new Intent(this, PlayerService.class));
        if (prefs().contains("background") || asking) return;
        asking = true;
        new AlertDialog.Builder(this, android.R.style.Theme_DeviceDefault_Dialog_Alert).setTitle("Keep playing in the background?")
                .setMessage("If yes, sound carries on when you leave the app or turn the screen off, which uses battery. "
                        + "If no, the app closes completely.\n\nYou can change this on the Room page.")
                .setPositiveButton("Keep playing", (d, w) -> choose(true))
                .setNegativeButton("Close when I leave", (d, w) -> choose(false))
                .setOnDismissListener(d -> asking = false).show();
    }

    /** Runs in the background only when the user agreed and something is playing; otherwise ends the whole process. */
    @Override protected void onStop() {
        super.onStop();
        PlayerService.visible = false;
        Log.i("DuoSpeaker", "left the app: background allowed=" + keep() + " playing=" + PlayerService.running);
        if (isChangingConfigurations() || keep() && PlayerService.running) { web.pauseTimers(); return; }
        stopService(new Intent(this, PlayerService.class));
        finish();
        PlayerService.exitSoon();
    }

    @Override protected void onStart() {
        super.onStart();
        PlayerService.visible = true;
        web.resumeTimers();
    }

    private final Runnable again = this::refresh;

    private void refresh() {
        boolean on = PlayerService.running;
        play.setEnabled(paired());
        // The page has its own controls; these are for when it cannot be shown.
        status.setVisibility(pageOk ? View.GONE : View.VISIBLE);
        play.setVisibility(pageOk ? View.GONE : View.VISIBLE);
        play.setText(on ? "Stop on this phone" : "Play on this phone");
        play.setTextColor(on ? 0xffe9ecee : 0xff1b1503);
        GradientDrawable g = new GradientDrawable();
        g.setCornerRadius(12 * getResources().getDisplayMetrics().density);
        g.setColor(on ? 0xff2a3036 : 0xfff2b84b);
        play.setBackground(g);
        status.setText(!paired() ? "Scan the QR code on your laptop's DuoSpeaker page, then tap “Open in the app”."
                : on ? PlayerService.status : "Not playing on this phone.");
        if (!paired()) return;
        SharedPreferences p = prefs();
        String url = "http://" + p.getString("host", "") + ":" + p.getInt("port", 8765)
                + "/?k=" + Uri.encode(p.getString("key", "")) + "&pc&app";
        boolean waiting = on && PlayerService.status.startsWith("Waiting");
        long wait = retryAt - SystemClock.elapsedRealtime();
        ui.removeCallbacks(again);
        if (!url.equals(shown) && (waiting || wait > 0)) ui.postDelayed(again, Math.max(wait, 1000));
        else if (!url.equals(shown)) { shown = url; pageOk = false; web.loadUrl(url); }
    }
}
