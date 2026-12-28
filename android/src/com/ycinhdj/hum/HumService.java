package com.ycinhdj.hum;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.BroadcastReceiver;
import android.content.Context;
import android.content.IntentFilter;
import android.media.AudioDeviceCallback;
import android.media.AudioDeviceInfo;
import android.media.AudioManager;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.media.MediaMetadata;
import android.media.session.MediaSession;
import android.os.Build;
import android.widget.RemoteViews;
import android.view.View;
import android.media.session.PlaybackState;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.SystemClock;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.util.HashSet;
import java.util.Set;

import java.io.BufferedReader;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.InetSocketAddress;
import java.net.Socket;
import java.net.URL;
import java.nio.charset.StandardCharsets;

/**
 * Mirrors the hum player (running in Termux) as a real Android media session, so the system draws its
 * media card: cover, seek bar, lock screen, Bluetooth and watch controls. hum's daemon listens on
 * 127.0.0.1:PORT and streams line-JSON state; button presses go back as {"cmd": ...} lines.
 * The service lives exactly as long as that connection.
 */
public class HumService extends Service {
    static final int PORT = 47811;
    static final String CHANNEL = "playback";
    static final int NOTE = 1, CHAPTERS_NOTE = 2;
    static final String CHAPTERS_CHANNEL = "chapters2";   // "chapters" was silent-section; this one sorts under the card
    String chapterSig = "";
    int chapterNow = -1, chapterCount = 0;
    int chapterLevel = 0;                                  // 0 full; 1 no widths; 2 no bar; 3 plain: what Android accepts
    JSONObject chapterState;

    final Handler main = new Handler(Looper.getMainLooper());
    MediaSession session;
    NotificationManager nm;
    volatile OutputStream out;
    final java.util.ArrayDeque<String> pending = new java.util.ArrayDeque<>();   // taps before the link was up (cold start)
    final java.util.concurrent.ExecutorService writer = java.util.concurrent.Executors.newSingleThreadExecutor();   // in order
    String widgetSig = "";
    long clockBase = 0;
    double clockPos = -1;
    long widgetAt = 0;
    final Runnable widgetNow = () -> { widgetAt = SystemClock.elapsedRealtime(); flush(); Widget.updateAll(this); };
    long lyricAt;
    JSONObject last;                                       // the newest state: kept here, written out when the widget draws
    static volatile JSONObject live;                       // (the same, for the widget's own redraws: resize, wake)
    boolean unsaved;
    final java.util.concurrent.ExecutorService thumbsPool = java.util.concurrent.Executors.newSingleThreadExecutor();
    volatile Set<String> thumbsWanted = new HashSet<>();
    volatile long thumbsRetry;                             // a fetch failed (offline): try the same lists again after this
    String metaSig = "", noteSig = "", playSig = "";
    long playPos, playAt;

    /** Write the newest state where the widget reads it (once per redraw, not once per message). */
    void flush() {
        if (unsaved && last != null) {
            Widget.save(this, last);
            unsaved = false;
        }
    }

    /** A new lyric line: into the widget's state, and on screen (only while it is on, at most every 2 s). */
    void lyric(String line, String forVid) {
        if (!running || !forVid.equals(vid) || last == null) return;
        try {
            if (line.equals(last.optString("lyric"))) return;
            last.put("lyric", line);
            unsaved = true;
        } catch (Exception e) {
            return;
        }
        android.os.PowerManager pm = (android.os.PowerManager) getSystemService(POWER_SERVICE);
        if (pm != null && !pm.isInteractive()) return;     // the next redraw (screen on) shows it
        if (!Widget.showsLyrics(this)) return;             // no widget big enough to show it: nothing to redraw
        long now = SystemClock.elapsedRealtime(), wait = Math.max(0, lyricAt + 2000 - now);
        main.removeCallbacks(lyricNow);
        main.postDelayed(lyricNow, wait);
    }

    final Runnable lyricNow = () -> { lyricAt = SystemClock.elapsedRealtime(); flush(); Widget.updateAll(this); };
    volatile boolean running = true;
    Thread link;

    volatile String vid = "";                              // (read by the cover threads)
    String artUrl = "", title = "hum", artist = "", album = "";
    long duration = 0;
    boolean playing = false;
    Bitmap art;
    final Object coverLock = new Object();

    AudioManager audio;
    boolean devicesSeen;                                   // the first callback lists what is already there
    final Runnable reloadAudio = () -> send("{\"cmd\":\"ao-reload\",\"why\":\"audio devices changed\"}");

    /** Bluetooth, the watch, headphones...: when outputs change, hum reopens its audio output (OpenSL ES can go silent). */
    final AudioDeviceCallback deviceCallback = new AudioDeviceCallback() {
        @Override public void onAudioDevicesAdded(AudioDeviceInfo[] d) { changed(); }
        @Override public void onAudioDevicesRemoved(AudioDeviceInfo[] d) { changed(); }
    };

    void changed() {
        if (!devicesSeen) { devicesSeen = true; return; }
        main.removeCallbacks(reloadAudio);
        main.postDelayed(reloadAudio, 1200);              // a route change comes as a burst: reload once, after it
    }

    /** Headphones unplugged: pause, like every Android player (so it doesn't blast from the speaker). */
    final BroadcastReceiver noisy = new BroadcastReceiver() {
        @Override public void onReceive(Context c, Intent i) {
            if (playing) send("{\"cmd\":\"pause\"}");
        }
    };

    @Override
    public void onCreate() {
        super.onCreate();
        nm = getSystemService(NotificationManager.class);
        NotificationChannel ch = new NotificationChannel(CHANNEL, "Playback", NotificationManager.IMPORTANCE_LOW);
        ch.setShowBadge(false);
        nm.createNotificationChannel(ch);
        // default importance, so it sorts above the silent ones (Termux's) right under the media card;
        // no sound, no vibration, and only alerts once: it never makes a noise or pops up
        NotificationChannel cc = new NotificationChannel(CHAPTERS_CHANNEL, "Chapters", NotificationManager.IMPORTANCE_DEFAULT);
        cc.setDescription("The chapters of the video playing, to tap, under the media card");
        cc.setShowBadge(false);
        cc.setSound(null, null);
        cc.enableVibration(false);
        cc.enableLights(false);
        nm.deleteNotificationChannel("chapters");
        nm.createNotificationChannel(cc);

        session = new MediaSession(this, "hum");
        session.setCallback(new MediaSession.Callback() {
            @Override public void onPlay() { send("{\"cmd\":\"play\"}"); }
            @Override public void onPause() { send("{\"cmd\":\"pause\"}"); }
            @Override public void onSkipToNext() { send("{\"cmd\":\"next\"}"); }
            @Override public void onSkipToPrevious() { send("{\"cmd\":\"prev\"}"); }
            @Override public void onStop() { send("{\"cmd\":\"pause\"}"); }
            @Override public void onSeekTo(long ms) { send("{\"cmd\":\"seek\",\"t\":" + (ms / 1000.0) + "}"); }
            @Override public void onCustomAction(String action, android.os.Bundle extras) {   // the card's ∞ and ⟲
                if ("autoplay".equals(action) || "loop".equals(action) || "like".equals(action)) send("{\"cmd\":\"" + action + "\"}");
            }
        });
        Intent open = getPackageManager().getLaunchIntentForPackage("com.termux");
        if (open != null) {
            session.setSessionActivity(PendingIntent.getActivity(this, 0, open, PendingIntent.FLAG_IMMUTABLE));
        }
        session.setActive(true);
        if (Build.VERSION.SDK_INT >= 29) startForeground(NOTE, build(), ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK);
        else startForeground(NOTE, build());                 // (the typed one is API 29+; the app runs from 26)

        audio = getSystemService(AudioManager.class);
        audio.registerAudioDeviceCallback(deviceCallback, main);
        registerReceiver(noisy, new IntentFilter(AudioManager.ACTION_AUDIO_BECOMING_NOISY), Context.RECEIVER_NOT_EXPORTED);

        link = new Thread(this::linkLoop, "hum-link");
        link.start();
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        String a = intent != null ? intent.getAction() : null;
        if ("account".equals(a) && intent.getStringExtra("cookie") != null) {   // Login's (or renew's) cookies
            try {
                send(new JSONObject().put("cmd", "account").put("cookie", intent.getStringExtra("cookie"))
                        .put("renew", intent.getBooleanExtra("renew", false)).toString());
            } catch (Exception ignored) {
            }
        } else if ("login-renew".equals(a)) main.post(this::renewLogin);
        else if ("login-debug".equals(a) && intent.getStringExtra("msg") != null) send(intent.getStringExtra("msg"));
        else if ("toggle".equals(a)) send("{\"cmd\":\"toggle\"}");
        else if ("next".equals(a)) send("{\"cmd\":\"next\"}");
        else if ("prev".equals(a)) send("{\"cmd\":\"prev\"}");
        else if ("autoplay".equals(a)) send("{\"cmd\":\"autoplay\"}");
        else if ("loop".equals(a)) send("{\"cmd\":\"loop\"}");
        else if ("like".equals(a)) send("{\"cmd\":\"like\"}");
        else if (("play-index".equals(a) || "row".equals(a)) && intent.getIntExtra("i", -1) >= 0) {   // a widget list row
            String kind = intent.getStringExtra("kind");
            int i = intent.getIntExtra("i", -1);
            String vid = intent.getStringExtra("vid");     // the song on that row: the list may have moved since
            String also = vid != null && vid.matches("[A-Za-z0-9_-]{11}") ? ",\"vid\":\"" + vid + "\"" : "";
            if ("download-chapter".equals(kind)) send("{\"cmd\":\"download\",\"kind\":\"chapter\",\"i\":" + i + "}");
            else if ("play-saved".equals(kind)) send("{\"cmd\":\"play-saved\",\"i\":" + i + also + "}");
            else if ("play-yours".equals(kind)) {                  // YOURS: a playlist, an album, the radio from your likes
                try {
                    send(new JSONObject().put("cmd", "play-yours").put("type", intent.getStringExtra("type")).put("id", intent.getStringExtra("id")).toString());
                } catch (Exception ignored) {
                }
            }
            else {
                if (kind == null || !(kind.equals("chapter") || kind.equals("loop-chapter"))) kind = "play-index";
                send("{\"cmd\":\"" + kind + "\",\"i\":" + i + ("play-index".equals(kind) ? also : "") + "}");
            }
        } else if ("chapter".equals(a) && intent.getIntExtra("i", -1) >= 0) {                 // the Chapters notification
            send("{\"cmd\":\"chapter\",\"i\":" + intent.getIntExtra("i", -1) + "}");
        } else if ("chapter-prev".equals(a) || "chapter-next".equals(a)) {
            int i = chapterNow + ("chapter-next".equals(a) ? 1 : -1);
            if (i >= 0 && i < chapterCount) send("{\"cmd\":\"chapter\",\"i\":" + i + "}");
        } else if ("chapter-loop".equals(a) && chapterNow >= 0) {
            send("{\"cmd\":\"loop-chapter\",\"i\":" + chapterNow + "}");
        } else if ("sleep".equals(a)) {                                                          // a tap on the total time
            send("{\"cmd\":\"sleep\"}");
        } else if ("queue-download".equals(a)) {                                                 // ⤓ ALL (again: stop)
            send("{\"cmd\":\"download\",\"kind\":\"queue\"}");
        } else if ("download".equals(a)) {                                                       // the widget's ⤓: the song
            send("{\"cmd\":\"download\",\"kind\":\"song\"}");
        } else if ("chapter-download".equals(a) && (intent.getIntExtra("i", -1) >= 0 || chapterNow >= 0)) {
            // the notification's ⤓ (the chapter playing), or the widget's ring of a chapter under way (its i)
            int i = intent.getIntExtra("i", -1) >= 0 ? intent.getIntExtra("i", -1) : chapterNow;
            send("{\"cmd\":\"download\",\"kind\":\"chapter\",\"i\":" + i + "}");
        } else if ("list-queue".equals(a) || "list-chapters".equals(a) || "list-saved".equals(a) || "list-yours".equals(a)) {                          // the widget's list tabs
            Prefs.setList(this, a.substring(5));
            flush();
            Widget.updateAll(this);
        }
        return START_NOT_STICKY;
    }

    /** Connect (retrying for a few seconds while hum starts), read state until hum goes away, then stop. */
    void linkLoop() {
        long giveUp = SystemClock.elapsedRealtime() + 20000;
        while (running) {
            try (Socket s = new Socket()) {
                s.connect(new InetSocketAddress("127.0.0.1", PORT), 2000);
                s.setSoTimeout(10000);                     // (the pairing answers at once; then no timeout)
                BufferedReader in = new BufferedReader(new InputStreamReader(s.getInputStream(), StandardCharsets.UTF_8));
                if (!pair(s.getOutputStream(), in)) break;     // not hum, or not paired with us: nothing to say
                s.setSoTimeout(0);
                out = s.getOutputStream();
                synchronized (pending) {
                    while (!pending.isEmpty()) send(pending.pollFirst());
                }
                String line;
                while ((line = in.readLine()) != null) {
                    final JSONObject j = new JSONObject(line);
                    boolean state = j.has("playing");      // a whole state; else a small message
                    if (!state && j.has("lyric")) {        // the line being sung: the widget's lyric line only
                        main.post(() -> lyric(j.optString("lyric"), j.optString("vid")));
                        continue;
                    }
                    if (!state && j.has("login")) {        // the account: renew its cookies quietly, or forget them
                        String l = j.optString("login");
                        if ("renew".equals(l)) main.post(this::renewLogin);
                        else if ("forget".equals(l)) main.post(() -> {
                            android.webkit.CookieManager.getInstance().removeAllCookies(null);
                            android.webkit.CookieManager.getInstance().flush();
                        });
                        if (!j.has("toast")) continue;
                    }
                    if (!state && j.has("toast")) {        // download news: a toast, not a new state
                        final String t = j.optString("toast");
                        main.post(() -> android.widget.Toast.makeText(this, "hum: " + t, android.widget.Toast.LENGTH_SHORT).show());
                        continue;
                    }
                    main.post(() -> apply(j));
                }
                break;                                     // hum quit: we are done
            } catch (Exception e) {
                out = null;
                if (SystemClock.elapsedRealtime() > giveUp) break;
                SystemClock.sleep(1000);
            }
        }
        out = null;
        main.post(this::stopSelf);
    }

    /** Any app can listen on 127.0.0.1 while hum is down, and any app can connect to hum: so each side shows it
     *  holds the key hum handed us (Launch's "key" extra) by an HMAC of the other's nonce. The key never goes out. */
    boolean pair(OutputStream o, BufferedReader in) throws Exception {
        String key = Prefs.key(this);
        String first = in.readLine();
        if (key.isEmpty() || first == null) return false;
        String nonce = new JSONObject(first).optString("challenge", "");
        if (nonce.isEmpty()) return false;
        byte[] r = new byte[16];
        new java.security.SecureRandom().nextBytes(r);
        String mine = hex(r);
        String hello = new JSONObject().put("cmd", "hello").put("lyrics", true).put("login", true)   // what this app understands
                .put("nonce", mine).put("mac", mac(key, "app:" + nonce)).toString();
        o.write((hello + "\n").getBytes(StandardCharsets.UTF_8));
        o.flush();
        String reply = in.readLine();
        if (reply == null) return false;
        byte[] want = mac(key, "hum:" + mine).getBytes(StandardCharsets.UTF_8);
        return java.security.MessageDigest.isEqual(want, new JSONObject(reply).optString("auth", "").getBytes(StandardCharsets.UTF_8));
    }

    static String mac(String key, String msg) throws Exception {
        javax.crypto.Mac m = javax.crypto.Mac.getInstance("HmacSHA256");
        m.init(new javax.crypto.spec.SecretKeySpec(key.getBytes(StandardCharsets.UTF_8), "HmacSHA256"));
        return hex(m.doFinal(msg.getBytes(StandardCharsets.UTF_8)));
    }

    static String hex(byte[] b) {
        StringBuilder s = new StringBuilder();
        for (byte x : b) s.append(String.format("%02x", x));
        return s.toString();
    }

    /** YouTube stopped taking the cookies hum has: open YouTube Music unseen (its page refreshes them, signed in
     *  as before) and hand the new ones over. Nothing to tap; if the session is gone, `hum login` again. */
    android.webkit.WebView renewing;

    void renewLogin() {
        if (renewing != null) return;
        try {
            renewing = new android.webkit.WebView(getApplicationContext());
        } catch (Exception e) {
            return;                                        // (no WebView on this phone)
        }
        Login.setup(renewing);
        final android.webkit.WebView w = renewing;
        Runnable end = () -> {
            if (renewing == w) {
                renewing = null;
                w.destroy();
            }
        };
        w.setWebViewClient(new android.webkit.WebViewClient() {
            @Override
            public void onPageFinished(android.webkit.WebView v, String url) {
                if (renewing != w || url == null || !url.startsWith(Login.MUSIC)) return;
                String c = Login.cookies();
                if (c != null) send(jsonAccount(c));
                main.post(end);
            }
        });
        w.loadUrl(Login.MUSIC + "/");
        main.postDelayed(end, 45000);
    }

    static String jsonAccount(String cookie) {
        try {
            return new JSONObject().put("cmd", "account").put("cookie", cookie).put("renew", true).toString();
        } catch (Exception e) {
            return "{}";
        }
    }

    void send(String msg) {
        final OutputStream o = out;
        if (o == null) {
            synchronized (pending) {
                if (pending.size() >= 8) pending.pollFirst();   // (a few taps, not a backlog)
                pending.addLast(msg);
            }
            return;
        }
        writer.execute(() -> {                             // one writer thread: commands arrive in the order tapped
            try {
                o.write((msg + "\n").getBytes(StandardCharsets.UTF_8));
                o.flush();
            } catch (Exception ignored) {
            }
        });
    }

    void apply(JSONObject j) {
        if (!running) return;                              // (a message that came in as the service stopped)
        String newVid = j.optString("vid", "");
        title = j.optString("title", newVid);
        artist = j.optString("artist", "");
        JSONArray chs = j.optJSONArray("chapters");        // a video with chapters: the card's one line is the chapter
        int ci = j.optInt("chapter", -1);                  // playing (the song, in a mix); the video's title goes below
        if (chs != null && ci >= 0 && ci < chs.length()) {
            artist = (ci + 1) + "/" + chs.length() + " · " + title;
            title = chs.optJSONObject(ci).optString("title", title);
        }
        album = j.optString("album", "");
        duration = (long) (j.optDouble("duration", 0) * 1000);
        playing = j.optBoolean("playing", false);
        long pos = (long) (j.optDouble("position", 0) * 1000);
        String url = j.optString("art", "");
        if (!newVid.equals(vid) || !url.equals(artUrl)) {
            vid = newVid;
            artUrl = url;
            art = null;
            if (!url.isEmpty()) fetchArt(url, newVid);
        }
        publishMeta();
        widget(j, newVid);
        boolean auto = j.optBoolean("autoplay");
        String lm = Widget.loopMode(j);
        liked = j.optBoolean("liked");
        account = j.optBoolean("account");
        // the session's position runs on by itself: tell it again only when something else changed, or it jumped
        long now = SystemClock.elapsedRealtime(), expect = playPos + (playing ? now - playAt : 0);
        String ps = vid + playing + auto + lm + liked + account;
        if (ps.equals(playSig) && Math.abs(pos - expect) < (playing ? 1500 : 200)) {   // paused: any seek counts
            notifyCard();
        } else {
            playSig = ps;
            playPos = pos;
            playAt = now;
            playbackState(auto, lm, pos);
            notifyCard();
        }
        try {
            chapters(j);
        } catch (Throwable e) {                            // never take the media card down with it; say what broke
            report(e);
        }
    }

    /** The media notification, rebuilt only when what it shows changed. */
    void notifyCard() {
        String ns = title + "\u0000" + artist + "\u0000" + playing + "\u0000" + System.identityHashCode(art);
        if (ns.equals(noteSig)) return;
        noteSig = ns;
        nm.notify(NOTE, build());
    }

    boolean liked, account;                                // the song playing is liked; signed in to YouTube Music

    void playbackState(boolean auto, String lm, long pos) {
        PlaybackState.Builder pb = new PlaybackState.Builder();
        if (account) pb.addCustomAction(new PlaybackState.CustomAction.Builder("like",   // ♥ first: the card shows the
                liked ? "Liked: take the like back" : "Like", liked ? R.drawable.w_heart : R.drawable.w_heart_off).build());   // first ones
        session.setPlaybackState(pb
                .addCustomAction(new PlaybackState.CustomAction.Builder("autoplay",
                        auto ? "Radio autoplay: on" : "Radio autoplay: off", auto ? R.drawable.w_auto : R.drawable.w_auto_off).build())
                .addCustomAction(new PlaybackState.CustomAction.Builder("loop",
                        lm.equals("chapter") ? "Repeat: this chapter" : lm.equals("track") ? "Repeat: this track" : "Repeat: off",
                        Widget.loopIcon(lm)).build())
                .setActions(PlaybackState.ACTION_PLAY | PlaybackState.ACTION_PAUSE | PlaybackState.ACTION_PLAY_PAUSE
                        | PlaybackState.ACTION_SKIP_TO_NEXT | PlaybackState.ACTION_SKIP_TO_PREVIOUS
                        | PlaybackState.ACTION_SEEK_TO | PlaybackState.ACTION_STOP)
                .setState(vid.isEmpty() ? PlaybackState.STATE_STOPPED : playing ? PlaybackState.STATE_PLAYING : PlaybackState.STATE_PAUSED,
                        pos, playing ? 1f : 0f, SystemClock.elapsedRealtime())
                .build());
    }

    void report(Throwable e) {
        java.io.StringWriter w = new java.io.StringWriter();
        e.printStackTrace(new java.io.PrintWriter(w));
        String t = w.toString();
        nm.notify(3, new Notification.Builder(this, CHAPTERS_CHANNEL).setSmallIcon(R.drawable.ic_hum)
                .setContentTitle("hum: chapters error").setContentText(t.length() > 1500 ? t.substring(0, 1500) : t)
                .setStyle(new Notification.BigTextStyle().bigText(t.length() > 1500 ? t.substring(0, 1500) : t)).build());
    }

    /** Under the media card (which can't show them): the video's chapters as a bar of segments as wide as
     *  each chapter, played ones in the cover's colour; tap one to play it. Only while a video with chapters plays. */
    void chapters(JSONObject j) {
        JSONArray chs = j.optJSONArray("chapters");
        int cur = j.optInt("chapter", -1);
        String lm = Widget.loopMode(j);
        boolean show = chs != null && chs.length() > 1 && !j.optString("vid", "").isEmpty();
        chapterNow = show ? cur : -1;
        chapterCount = show ? chs.length() : 0;
        String sig = show ? j.optString("vid") + cur + lm + j.optBoolean("playing") + j.optString("accent")
                + "/" + chs.length() + "/" + Math.round(j.optDouble("duration", 0)) : "";   // (widths: the length)
        if (sig.equals(chapterSig)) return;
        chapterSig = sig;
        chapterState = j;
        if (!show) {
            nm.cancel(CHAPTERS_NOTE);
            return;
        }
        int accent = Widget.lighten(Widget.accent(j));
        double dur = j.optDouble("duration", 0);
        if (dur <= 0) dur = chs.optJSONObject(chs.length() - 1).optDouble("end", 1);
        android.util.DisplayMetrics dm = getResources().getDisplayMetrics();
        // the notification's content width, a little under: the screen's short side (in landscape the shade is no
        // wider than in portrait), and no more than a tablet's shade
        float barPx = Math.min(Math.min(dm.widthPixels, dm.heightPixels), 600 * dm.density) - 88 * dm.density;
        boolean sized = chapterLevel == 0 && Build.VERSION.SDK_INT >= 31;   // can segments get their own width?
        RemoteViews small = new RemoteViews(getPackageName(), R.layout.n_chapters);
        RemoteViews big = new RemoteViews(getPackageName(), R.layout.n_chapters_big);
        String name = cur >= 0 && cur < chs.length() ? chs.optJSONObject(cur).optString("title") : "";
        String[] sb = Widget.credit(name);
        String song = sb[0], by = sb[1];
        String head = cur >= 0 ? (cur + 1) + "/" + chs.length() + "  " + song : chs.length() + " chapters";
        for (RemoteViews v : new RemoteViews[]{small, big}) {
            v.setTextViewText(R.id.ch_name, (lm.equals("chapter") ? "⟲ " : "") + head);
            // at most 60 segments (thinner ones can't be tapped): a longer mix shows the 60 around the chapter playing
            // (fixed 10 dp segments, where widths can't be set: only as many as fit, or the bar runs off the edge)
            int n = Math.min(chs.length(), sized ? 60 : Math.max(1, (int) (barPx / (10 * dm.density))));
            int from = Math.max(0, Math.min(cur - n / 2, chs.length() - n));
            double[] len = new double[n];
            for (int k = 0; k < n; k++) {
                JSONObject c = chs.optJSONObject(from + k);
                len[k] = c.optDouble("end", 0) - c.optDouble("start", 0);
            }
            float[] px = widths(len, barPx, 3 * dm.density);
            for (int k = from; k < from + n; k++) {
                boolean last = k == from + n - 1;
                RemoteViews seg = new RemoteViews(getPackageName(), last ? R.layout.n_seg_last : R.layout.n_seg);
                if (chapterLevel >= 2) break;
                if (!last && sized) {
                    seg.setViewLayoutWidth(R.id.seg, px[k - from], android.util.TypedValue.COMPLEX_UNIT_PX);
                }
                int col = k < cur ? (accent & 0xFFFFFF) | 0x80000000 : k == cur ? accent : 0x50888888;
                seg.setInt(R.id.seg_bar, "setColorFilter", col);
                if (k == cur && Build.VERSION.SDK_INT >= 31)  // the chapter playing stands taller
                    seg.setViewLayoutHeight(R.id.seg_bar, 10, android.util.TypedValue.COMPLEX_UNIT_DIP);
                seg.setOnClickPendingIntent(R.id.seg, PendingIntent.getService(this, 100 + k,
                        new Intent(this, HumService.class).setAction("chapter").putExtra("i", k), PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT));
                v.addView(R.id.ch_bar, seg);
            }
        }
        if (art != null) {                                 // the cover, rounded, beside the chapter's name
            Bitmap cov = Widget.rounded(Bitmap.createScaledBitmap(art, 144, 144, true), 20);
            for (RemoteViews v : new RemoteViews[]{small, big}) {
                v.setImageViewBitmap(R.id.ch_cover, cov);
                v.setViewVisibility(R.id.ch_cover, View.VISIBLE);
            }
        }
        big.setTextViewText(R.id.ch_sub, by.isEmpty() ? j.optString("title") : by);   // the artist, else the video
        big.setOnClickPendingIntent(R.id.ch_prev, action("chapter-prev"));
        big.setOnClickPendingIntent(R.id.ch_next, action("chapter-next"));
        big.setOnClickPendingIntent(R.id.ch_loop, action("chapter-loop"));
        big.setOnClickPendingIntent(R.id.ch_dl, action("chapter-download"));
        big.setInt(R.id.ch_dl, "setColorFilter", 0xFF9A9A9A);
        big.setInt(R.id.ch_prev, "setColorFilter", 0xFF9A9A9A);
        big.setInt(R.id.ch_next, "setColorFilter", 0xFF9A9A9A);
        big.setInt(R.id.ch_loop, "setColorFilter", lm.equals("chapter") ? accent : 0xFF9A9A9A);
        Notification.Builder nb = new Notification.Builder(this, CHAPTERS_CHANNEL)
                .setSmallIcon(R.drawable.ic_hum)
                .setContentTitle((chapterLevel > 0 ? "[v" + chapterLevel + "] " : "") + head);
        if (chapterLevel < 3) {
            if (chapterLevel > 0) {
                small.setTextViewText(R.id.ch_name, "[v" + chapterLevel + "] " + head);
                big.setTextViewText(R.id.ch_name, "[v" + chapterLevel + "] " + head);
            }
            nb.setStyle(new Notification.DecoratedCustomViewStyle()).setCustomContentView(small).setCustomBigContentView(big);
        } else {
            nb.setContentText(by.isEmpty() ? title : by);
        }
        Notification n = nb
                .setOngoing(true)
                .setCategory(Notification.CATEGORY_TRANSPORT)
                .setPriority(Notification.PRIORITY_DEFAULT)
                .setOnlyAlertOnce(true)
                .setShowWhen(false)
                .setColor(accent)
                .setGroup("hum-chapters")
                .setVisibility(Notification.VISIBILITY_PUBLIC)
                .setContentIntent(session.getController().getSessionActivity())
                .build();
        nm.notify(CHAPTERS_NOTE, n);
        main.postDelayed(chapterCheck, 3000);
    }

    /** Segment widths that add up to `total`: each chapter by its length, but none thinner than `min` (a tap
     *  target); the room the thin ones take comes off the long ones, so the bar never runs past the edge. */
    static float[] widths(double[] len, float total, float min) {
        int n = len.length;
        min = Math.min(min, total / Math.max(1, n));
        boolean[] thin = new boolean[n];
        float[] out = new float[n];
        for (boolean again = true; again; ) {
            again = false;
            double rest = 0;
            int nThin = 0;
            for (int k = 0; k < n; k++) if (thin[k]) nThin++; else rest += Math.max(0, len[k]);
            float room = total - nThin * min;
            for (int k = 0; k < n; k++) {
                if (thin[k]) { out[k] = min; continue; }
                out[k] = rest > 0 ? (float) (Math.max(0, len[k]) / rest * room) : room / (n - nThin);
                if (out[k] < min) { thin[k] = true; again = true; }
            }
        }
        return out;
    }

    /** Android drops a custom notification it can't draw, silently: check it is there, else try a simpler one. */
    final Runnable chapterCheck = () -> {
        if (!running || chapterSig.isEmpty() || chapterState == null || chapterLevel >= 3 || !nm.areNotificationsEnabled()) return;
        for (android.service.notification.StatusBarNotification sb : nm.getActiveNotifications())
            if (sb.getId() == CHAPTERS_NOTE) return;
        chapterLevel++;
        chapterSig = "";
        try {
            chapters(chapterState);
        } catch (Throwable e) {
            report(e);
        }
    };

    void publishMeta() {
        String ms = title + "\u0000" + artist + "\u0000" + album + "\u0000" + duration + "\u0000" + System.identityHashCode(art);
        if (ms.equals(metaSig)) return;                    // (the cover goes over binder: only when it changed)
        metaSig = ms;
        MediaMetadata.Builder m = new MediaMetadata.Builder()
                .putString(MediaMetadata.METADATA_KEY_TITLE, title)
                .putString(MediaMetadata.METADATA_KEY_ARTIST, artist)
                .putString(MediaMetadata.METADATA_KEY_ALBUM, album)
                .putLong(MediaMetadata.METADATA_KEY_DURATION, duration);
        if (art != null) m.putBitmap(MediaMetadata.METADATA_KEY_ALBUM_ART, art);
        session.setMetadata(m.build());
    }

    void fetchArt(String url, String forVid) {
        new Thread(() -> {
            try {
                HttpURLConnection c = (HttpURLConnection) new URL(url).openConnection();
                c.setConnectTimeout(8000);
                c.setReadTimeout(8000);
                try (InputStream is = c.getInputStream()) {
                    Bitmap b = BitmapFactory.decodeStream(is);
                    if (b == null) return;
                    int side = Math.min(b.getWidth(), b.getHeight());   // video thumbs are 16:9: keep the square middle
                    final Bitmap sq = Bitmap.createBitmap(b, (b.getWidth() - side) / 2, (b.getHeight() - side) / 2, side, side);
                    synchronized (coverLock) {          // the widget's cover files: only for the song still playing
                        if (!running || !forVid.equals(vid)) return;    // (a ⏭ then ⏮: the skipped song's cover arrives late)
                        Widget.saveCover(this, sq, forVid);
                    }
                    main.post(() -> {
                        if (!running || !forVid.equals(vid)) return;
                        main.removeCallbacks(widgetNow);
                        widgetNow.run();
                        art = sq;
                        publishMeta();
                        notifyCard();
                        if (chapterState != null && !chapterSig.isEmpty()) {   // put the new cover on the Chapters notification
                            chapterSig = "";
                            try {
                                chapters(chapterState);
                            } catch (Throwable e) {
                                report(e);
                            }
                        }
                    });
                }
            } catch (Exception ignored) {
            }
        }).start();
    }

    /** Save the state for the widget and redraw it when something it shows changed (not on every heartbeat). */
    void widget(JSONObject j, String forVid) {
        long now = SystemClock.elapsedRealtime();
        try {
            j.put("connected", true);
            j.put("at", now);                              // the widget's clock counts from here
        } catch (Exception ignored) {
        }
        last = j;
        live = j;
        unsaved = true;
        // the clock's start: redraw when it jumps (a seek, a chapter loop wrapping), not as it runs
        long base = now - (long) (j.optDouble("position", 0) * 1000);
        double pos = j.optDouble("position", 0);
        boolean jumped = j.optBoolean("playing") ? Math.abs(base - clockBase) > 2500 : Math.abs(pos - clockPos) > 1;  // paused: a seek
        clockBase = base;
        clockPos = pos;
        JSONArray q = j.optJSONArray("queue");
        StringBuilder sig = new StringBuilder(forVid).append(j.optBoolean("playing")).append(j.optBoolean("autoplay")).append(Widget.loopMode(j)).append(j.optInt("index")).append(j.optInt("count"))
                .append('⤓').append(j.optString("dl_label")).append(j.optBoolean("saved")).append(j.optJSONArray("saved_ch")).append(j.optBoolean("offline")).append(j.optJSONArray("batch")).append(j.optInt("to_save")).append(j.optString("sleep")).append('§').append(j.optInt("chapter", -1)).append('/').append(j.optJSONArray("chapters") == null ? 0 : j.optJSONArray("chapters").length());
        if (q != null) for (int k = 0; k < q.length(); k++) sig.append(q.optJSONObject(k).optString("vid"));
        JSONArray lib = j.optJSONArray("library");
        sig.append('♥').append(j.optBoolean("liked")).append(j.optBoolean("account"));
        JSONArray yr = j.optJSONArray("yours");
        if (yr != null) for (int k = 0; k < yr.length(); k++) sig.append(yr.optJSONObject(k).optString("id"));
        sig.append('♫');
        if (lib != null) for (int k = 0; k < lib.length(); k++) sig.append(lib.optJSONObject(k).optString("vid"));
        boolean changed = !sig.toString().equals(widgetSig) || jumped;
        boolean newTrack = !widgetSig.startsWith(forVid) || widgetSig.isEmpty();
        widgetSig = sig.toString();
        fetchThumbs(q, lib, j.optJSONArray("yours"));
        if (newTrack && !forVid.isEmpty()) {               // give the new cover a moment to arrive
            main.removeCallbacks(widgetNow);
            main.postDelayed(widgetNow, 2500);
        } else if (changed || SystemClock.elapsedRealtime() - widgetAt > 60000) {   // progress: once a minute
            main.removeCallbacks(widgetNow);
            widgetNow.run();
        }                                                  // (else: a redraw already on its way stays on its way)
    }

    /** Small rounded covers for the widget's up-next list, cached as files; stale ones are dropped. One worker, in
     *  order; nothing at all without a widget on the home screen. */
    void fetchThumbs(JSONArray q, JSONArray lib, JSONArray yours) {
        if (q == null && lib == null && yours == null || !Widget.showsLyrics(this)) return;   // (only the full widget has the lists)
        final java.util.Map<String, String> urls = new java.util.HashMap<>();   // file key -> where its picture is
        if (q != null) for (int k = 1; k < q.length() && k <= Widget.QUEUE_MAX; k++) urls.put(q.optJSONObject(k).optString("vid"), "");
        if (lib != null) for (int k = 0; k < lib.length() && k < Widget.SAVED_MAX; k++) urls.put(lib.optJSONObject(k).optString("vid"), "");
        if (yours != null) for (int k = 0; k < yours.length() && k < Widget.YOURS_MAX; k++) {
            JSONObject t = yours.optJSONObject(k);
            String u = t == null ? "" : t.optString("thumb", "");
            if (u.startsWith("https://")) urls.put(Widget.thumbKey(t), u);
        }
        final Set<String> want = new HashSet<>(urls.keySet());
        if (want.equals(thumbsWanted) && SystemClock.elapsedRealtime() < thumbsRetry) return;   // done, or on its way
        thumbsWanted = want;
        thumbsRetry = Long.MAX_VALUE;                      // (on its way: the same lists again wait for it)
        thumbsPool.execute(() -> {
            if (want != thumbsWanted) return;              // a newer list came: that job does it
            boolean got = false, failed = false;
            for (String v : want) {
                if (!running || want != thumbsWanted) return;   // a newer list came: its own job takes over
                File f = Widget.file(this, "t_" + v + ".png");
                if (v.isEmpty() || f.exists()) continue;
                try {
                    String u = urls.get(v);
                    HttpURLConnection c = (HttpURLConnection) new URL(u == null || u.isEmpty() ? "https://i.ytimg.com/vi/" + v + "/mqdefault.jpg" : u).openConnection();
                    c.setConnectTimeout(8000);
                    c.setReadTimeout(8000);
                    try (InputStream is = c.getInputStream()) {
                        Bitmap b = BitmapFactory.decodeStream(is);
                        if (b == null) { failed = true; continue; }
                        int side = Math.min(b.getWidth(), b.getHeight());
                        Bitmap sq = Bitmap.createBitmap(b, (b.getWidth() - side) / 2, (b.getHeight() - side) / 2, side, side);
                        Widget.saveImage(this, "t_" + v + ".png", Widget.rounded(Bitmap.createScaledBitmap(sq, 80, 80, true), 14));
                        got = true;
                    }
                } catch (Exception e) {
                    failed = true;
                }
            }
            thumbsRetry = failed ? SystemClock.elapsedRealtime() + 60000 : Long.MAX_VALUE;   // retry in a minute
            Set<String> keep = thumbsWanted;               // prune against the newest lists only
            if (keep == want) {
                File[] old = Widget.file(this, "x").getParentFile().listFiles((d, n) -> n.startsWith("t_"));
                if (old != null) for (File f : old) if (!keep.contains(f.getName().substring(2, f.getName().length() - 4))) f.delete();
            }
            if (got && running) main.post(widgetNow);
        });
    }

    PendingIntent action(String a) {
        return PendingIntent.getService(this, a.hashCode(), new Intent(this, HumService.class).setAction(a), PendingIntent.FLAG_IMMUTABLE);
    }

    Notification build() {
        Notification.Builder b = new Notification.Builder(this, CHANNEL)
                .setSmallIcon(R.drawable.ic_hum)
                .setContentTitle(title)
                .setContentText(artist)
                .setLargeIcon(art)
                .setVisibility(Notification.VISIBILITY_PUBLIC)
                .setOngoing(playing)
                .setShowWhen(false)
                .setContentIntent(session.getController().getSessionActivity())
                .addAction(new Notification.Action.Builder(android.R.drawable.ic_media_previous, "Previous", action("prev")).build())
                .addAction(new Notification.Action.Builder(playing ? android.R.drawable.ic_media_pause : android.R.drawable.ic_media_play,
                        playing ? "Pause" : "Play", action("toggle")).build())
                .addAction(new Notification.Action.Builder(android.R.drawable.ic_media_next, "Next", action("next")).build())
                .setStyle(new Notification.MediaStyle().setMediaSession(session.getSessionToken()).setShowActionsInCompactView(0, 1, 2));
        return b.build();
    }

    @Override
    public void onDestroy() {
        running = false;
        writer.shutdown();
        thumbsPool.shutdownNow();
        for (Runnable r : new Runnable[]{widgetNow, lyricNow, chapterCheck, reloadAudio}) main.removeCallbacks(r);
        flush();
        live = null;
        JSONObject last = Widget.load(this);                // hum went away: the widget shows the last song, paused
        try {
            last.put("connected", false);
            last.put("playing", false);
        } catch (Exception ignored) {
        }
        Widget.save(this, last);
        main.removeCallbacks(widgetNow);
        Widget.updateAll(this);
        audio.unregisterAudioDeviceCallback(deviceCallback);
        unregisterReceiver(noisy);
        nm.cancel(CHAPTERS_NOTE);
        session.setActive(false);
        session.release();
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent i) {
        return null;
    }
}
