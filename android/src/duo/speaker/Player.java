package duo.speaker;

import android.media.*;
import java.nio.*;
import java.util.*;

/** Plays numbered samples so that each one is audible at the moment the laptop's clock says it should be. */
final class Player extends Thread {
    static final int SR = 48000, N = 1 << 18, M = N - 1, BLOCK = 480;

    private final float[] left = new float[N], right = new float[N];
    private long head;                 // one past the newest sample received
    private double epoch = Double.NaN, delay = 0.4;
    private double rp = Double.NaN, err;
    private final ArrayDeque<double[]> pings = new ArrayDeque<>();  // {round trip, offset}
    private double clock = Double.NaN;
    volatile double trim;
    volatile boolean muted;
    private volatile boolean stop;
    volatile long lastMiss, lastSound = android.os.SystemClock.elapsedRealtime();
    volatile int misses, jumps;
    volatile double errMs, spareMs, latencyMs, rttMs;

    Player() { super("player"); }

    static double nowMs() { return System.nanoTime() / 1e6; }

    synchronized void audio(byte[] b) {
        ByteBuffer d = ByteBuffer.wrap(b).order(ByteOrder.LITTLE_ENDIAN);
        long idx = (long) d.getDouble();
        epoch = d.getDouble();
        delay = d.getDouble();
        int n = d.remaining() / 4;
        boolean sound = false;
        if (idx < head - SR) { head = idx; rp = Double.NaN; }  // laptop app restarted
        for (long i = Math.max(head, idx - N); i < idx; i++) left[(int) (i & M)] = right[(int) (i & M)] = 0;
        for (int i = 0; i < n; i++) {
            int k = (int) ((idx + i) & M);
            left[k] = d.getShort() / 32768f;
            right[k] = d.getShort() / 32768f;
            if (left[k] != 0) sound = true;
        }
        if (sound) lastSound = android.os.SystemClock.elapsedRealtime();
        head = idx + n;
    }

    synchronized void pong(double sent, double server) {
        double t = nowMs();
        pings.addLast(new double[]{t - sent, server - (t + sent) / 2});
        if (pings.size() > 40) pings.removeFirst();
        double[] best = pings.getFirst();
        for (double[] p : pings) if (p[0] < best[0]) best = p;
        clock = best[1];
        rttMs = best[0];
    }

    synchronized void disconnected() { pings.clear(); clock = epoch = rp = Double.NaN; head = 0; }

    void quit() { stop = true; }

    /** Fills `out`; `heard` is the local time (ms) its first frame leaves the speaker. */
    private synchronized void render(float[] out, double heard) {
        if (Double.isNaN(epoch) || Double.isNaN(clock) || Double.isNaN(heard)) { Arrays.fill(out, 0); return; }
        double target = ((heard + clock + trim) / 1000 - delay - epoch) * SR;
        if (Double.isNaN(rp)) { rp = target; err = 0; }
        double d = target - rp;
        if (Math.abs(d) > .03 * SR) { rp = target; d = err = 0; jumps++; }
        err += (d - err) * .05;
        double rate = 1 + Math.max(-.004, Math.min(.004, err / SR / 1.5));
        int miss = 0;
        for (int i = 0; i < BLOCK; i++, rp += rate) {
            long k = (long) Math.floor(rp);
            if (k + 1 >= head || k < head - N + SR || k < 0) { out[2 * i] = out[2 * i + 1] = 0; miss++; continue; }
            float f = (float) (rp - k);
            int a = (int) (k & M), b = (int) ((k + 1) & M);
            out[2 * i] = left[a] * (1 - f) + left[b] * f;
            out[2 * i + 1] = right[a] * (1 - f) + right[b] * f;
        }
        if (miss > 0) { misses++; lastMiss = System.currentTimeMillis(); }
        errMs = err / SR * 1000;
        spareMs = (head - rp) / SR * 1000;
        if (muted) Arrays.fill(out, 0);
    }

    @Override public void run() {
        android.os.Process.setThreadPriority(android.os.Process.THREAD_PRIORITY_URGENT_AUDIO);
        while (!stop) {
            AudioTrack t = null;
            try {
                t = open();
                play(t);
            } catch (RuntimeException e) {
                android.util.Log.w("DuoSpeaker", "audio output restarted", e);
                try { sleep(500); } catch (InterruptedException ignored) { }
            } finally {
                if (t != null) t.release();
            }
        }
    }

    private static AudioTrack open() {
        AudioFormat f = new AudioFormat.Builder().setSampleRate(SR).setEncoding(AudioFormat.ENCODING_PCM_FLOAT)
                .setChannelMask(AudioFormat.CHANNEL_OUT_STEREO).build();
        int min = AudioTrack.getMinBufferSize(SR, AudioFormat.CHANNEL_OUT_STEREO, AudioFormat.ENCODING_PCM_FLOAT);
        return new AudioTrack.Builder().setAudioFormat(f)
                .setAudioAttributes(new AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA)
                        .setContentType(AudioAttributes.CONTENT_TYPE_MUSIC).build())
                .setPerformanceMode(AudioTrack.PERFORMANCE_MODE_LOW_LATENCY)
                .setBufferSizeInBytes(Math.max(min, BLOCK * 8 * 4)).build();  // at least 40 ms
    }

    private void play(AudioTrack t) {
        float[] out = new float[BLOCK * 2];
        AudioTimestamp ts = new AudioTimestamp();
        // Median of recent clock readings: phones occasionally misreport by over 100 ms.
        double[] maps = new double[101];
        int count = 0, turn = 0;
        long written = 0;
        double map = Double.NaN;  // local time (ms) at which frame 0 left the speaker
        t.play();
        while (!stop) {
            if (++turn % 2 == 0 && t.getTimestamp(ts) && ts.framePosition > 0) {
                maps[count++ % maps.length] = ts.nanoTime / 1e6 - ts.framePosition * 1000.0 / SR;
                double[] s = Arrays.copyOf(maps, Math.min(count, maps.length));
                Arrays.sort(s);
                double m = s[s.length / 2];
                map = Double.isNaN(map) || Math.abs(m - map) > 10 ? m : map + (m - map) * .04;
            }
            double heard = count < 10 ? Double.NaN : map + written * 1000.0 / SR;
            latencyMs = heard - nowMs();
            render(out, heard);
            int n = t.write(out, 0, out.length, AudioTrack.WRITE_BLOCKING);
            if (n < 0) throw new IllegalStateException("AudioTrack error " + n);
            written += n / 2;
        }
        t.pause();
    }
}
