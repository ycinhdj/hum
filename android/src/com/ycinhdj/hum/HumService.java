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
import android.media.VolumeProvider;
import android.media.session.MediaSession;
import android.media.session.PlaybackState;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.os.SystemClock;

import org.json.JSONObject;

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
    static final int NOTE = 1;

    final Handler main = new Handler(Looper.getMainLooper());
    MediaSession session;

    /** The phone's volume keys (and the card's volume slider) drive hum's own volume, in 5% steps. */
    static final int STEPS = 20;
    final VolumeProvider volume = new VolumeProvider(VolumeProvider.VOLUME_CONTROL_ABSOLUTE, STEPS, 0) {
        @Override public void onSetVolumeTo(int v) { setVol(v); }
        @Override public void onAdjustVolume(int direction) { setVol(getCurrentVolume() + direction); }
    };

    void setVol(int v) {
        v = Math.max(0, Math.min(STEPS, v));
        volume.setCurrentVolume(v);
        send("{\"cmd\":\"volume\",\"value\":" + v * (100 / STEPS) + "}");
    }
    NotificationManager nm;
    volatile OutputStream out;
    volatile boolean running = true;
    Thread link;

    String vid = "", artUrl = "", title = "hum", artist = "", album = "";
    long duration = 0;
    boolean playing = false;
    Bitmap art;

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

        session = new MediaSession(this, "hum");
        session.setCallback(new MediaSession.Callback() {
            @Override public void onPlay() { send("{\"cmd\":\"play\"}"); }
            @Override public void onPause() { send("{\"cmd\":\"pause\"}"); }
            @Override public void onSkipToNext() { send("{\"cmd\":\"next\"}"); }
            @Override public void onSkipToPrevious() { send("{\"cmd\":\"prev\"}"); }
            @Override public void onStop() { send("{\"cmd\":\"pause\"}"); }
            @Override public void onSeekTo(long ms) { send("{\"cmd\":\"seek\",\"t\":" + (ms / 1000.0) + "}"); }
        });
        Intent open = getPackageManager().getLaunchIntentForPackage("com.termux");
        if (open != null) {
            session.setSessionActivity(PendingIntent.getActivity(this, 0, open, PendingIntent.FLAG_IMMUTABLE));
        }
        session.setPlaybackToRemote(volume);
        session.setActive(true);
        startForeground(NOTE, build(), ServiceInfo.FOREGROUND_SERVICE_TYPE_MEDIA_PLAYBACK);

        audio = getSystemService(AudioManager.class);
        audio.registerAudioDeviceCallback(deviceCallback, main);
        registerReceiver(noisy, new IntentFilter(AudioManager.ACTION_AUDIO_BECOMING_NOISY), Context.RECEIVER_NOT_EXPORTED);

        link = new Thread(this::linkLoop, "hum-link");
        link.start();
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        String a = intent != null ? intent.getAction() : null;
        if ("toggle".equals(a)) send("{\"cmd\":\"toggle\"}");
        else if ("next".equals(a)) send("{\"cmd\":\"next\"}");
        else if ("prev".equals(a)) send("{\"cmd\":\"prev\"}");
        return START_NOT_STICKY;
    }

    /** Connect (retrying for a few seconds while hum starts), read state until hum goes away, then stop. */
    void linkLoop() {
        long giveUp = SystemClock.elapsedRealtime() + 20000;
        while (running) {
            try (Socket s = new Socket()) {
                s.connect(new InetSocketAddress("127.0.0.1", PORT), 2000);
                out = s.getOutputStream();
                BufferedReader in = new BufferedReader(new InputStreamReader(s.getInputStream(), StandardCharsets.UTF_8));
                String line;
                while ((line = in.readLine()) != null) {
                    final JSONObject j = new JSONObject(line);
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

    void send(String msg) {
        final OutputStream o = out;
        if (o == null) return;
        new Thread(() -> {
            try {
                synchronized (HumService.this) {
                    o.write((msg + "\n").getBytes(StandardCharsets.UTF_8));
                    o.flush();
                }
            } catch (Exception ignored) {
            }
        }).start();
    }

    void apply(JSONObject j) {
        String newVid = j.optString("vid", "");
        title = j.optString("title", newVid);
        artist = j.optString("artist", "");
        album = j.optString("album", "");
        duration = (long) (j.optDouble("duration", 0) * 1000);
        playing = j.optBoolean("playing", false);
        if (j.has("volume")) volume.setCurrentVolume(Math.max(0, Math.min(STEPS, (int) Math.round(j.optDouble("volume") / (100.0 / STEPS)))));
        long pos = (long) (j.optDouble("position", 0) * 1000);
        String url = j.optString("art", "");
        if (!newVid.equals(vid) || !url.equals(artUrl)) {
            vid = newVid;
            artUrl = url;
            art = null;
            if (!url.isEmpty()) fetchArt(url, newVid);
        }
        publishMeta();
        session.setPlaybackState(new PlaybackState.Builder()
                .setActions(PlaybackState.ACTION_PLAY | PlaybackState.ACTION_PAUSE | PlaybackState.ACTION_PLAY_PAUSE
                        | PlaybackState.ACTION_SKIP_TO_NEXT | PlaybackState.ACTION_SKIP_TO_PREVIOUS
                        | PlaybackState.ACTION_SEEK_TO | PlaybackState.ACTION_STOP)
                .setState(vid.isEmpty() ? PlaybackState.STATE_STOPPED : playing ? PlaybackState.STATE_PLAYING : PlaybackState.STATE_PAUSED,
                        pos, playing ? 1f : 0f, SystemClock.elapsedRealtime())
                .build());
        nm.notify(NOTE, build());
    }

    void publishMeta() {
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
                    main.post(() -> {
                        if (!forVid.equals(vid)) return;
                        art = sq;
                        publishMeta();
                        nm.notify(NOTE, build());
                    });
                }
            } catch (Exception ignored) {
            }
        }).start();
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
        audio.unregisterAudioDeviceCallback(deviceCallback);
        unregisterReceiver(noisy);
        session.setActive(false);
        session.release();
        super.onDestroy();
    }

    @Override
    public IBinder onBind(Intent i) {
        return null;
    }
}
