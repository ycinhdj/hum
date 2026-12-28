package com.ycinhdj.hum;

import android.app.PendingIntent;
import android.appwidget.AppWidgetManager;
import android.appwidget.AppWidgetProvider;
import android.content.ComponentName;
import android.content.Context;
import android.content.Intent;
import android.content.res.ColorStateList;
import android.graphics.Bitmap;
import android.graphics.BitmapFactory;
import android.graphics.BitmapShader;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.graphics.RectF;
import android.graphics.Shader;
import android.os.Build;
import java.util.HashSet;
import java.util.Set;
import android.os.Bundle;
import android.os.SystemClock;
import android.util.SizeF;
import android.view.View;
import android.widget.RemoteViews;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.util.HashMap;
import java.util.Map;

/**
 * The home-screen widget. It draws from the last state the service saved (JSON + images on disk), so it
 * survives reboots and hum quitting. Android picks one of five layouts by the widget's size:
 * tiny (cover + play), square (cover + title + play), strip (one row), card (player), full (player + up next).
 */
public class Widget extends AppWidgetProvider {
    static final String PREFS = "widget", STATE = "state";
    static final int QUEUE_MAX = 12, CHAPTERS_MAX = 100, SAVED_MAX = 60, YOURS_MAX = 40;

    @Override
    public void onUpdate(Context c, AppWidgetManager m, int[] ids) {
        render(c, m, ids);
    }

    @Override
    public void onAppWidgetOptionsChanged(Context c, AppWidgetManager m, int id, Bundle o) {
        render(c, m, new int[]{id});                       // before Android 12 a resize means re-rendering ourselves
    }

    // ------------------------------------------------------------------ state, written by HumService

    static void save(Context c, JSONObject state) {
        c.getSharedPreferences(PREFS, 0).edit().putString(STATE, state.toString()).apply();
    }

    static JSONObject load(Context c) {
        JSONObject live = HumService.live;                 // the newest state, while the app is connected
        if (live != null) return live;
        try {
            return new JSONObject(c.getSharedPreferences(PREFS, 0).getString(STATE, "{}"));
        } catch (Exception e) {
            return new JSONObject();
        }
    }

    static File file(Context c, String name) {
        File d = new File(c.getFilesDir(), "widget");
        d.mkdirs();
        return new File(d, name);
    }

    /** Written to a temp file and renamed, so a render never reads a half-written image. */
    static void saveImage(Context c, String name, Bitmap b) {
        synchronized (decoded) {
            decoded.remove(name);                          // a new picture under the same name: decode it afresh
        }
        File tmp = file(c, name + ".tmp");
        try (FileOutputStream o = new FileOutputStream(tmp)) {
            b.compress(Bitmap.CompressFormat.PNG, 100, o);
        } catch (Exception e) {
            return;
        }
        tmp.renameTo(file(c, name));
    }

    static final Map<String, Object[]> decoded = new HashMap<>();   // name -> {lastModified, Bitmap}: decode once

    static Bitmap loadImage(Context c, String name) {
        File f = file(c, name);
        long t = f.lastModified() * 31 + f.length();       // (0: not there; the size too: two saves in one tick)
        synchronized (decoded) {
            Object[] hit = decoded.get(name);
            if (hit != null && (long) hit[0] == t) return (Bitmap) hit[1];
            Bitmap b = t != 0 ? BitmapFactory.decodeFile(f.getPath()) : null;
            if (b == null) return null;                    // (not there, or half written: look again next time)
            if (decoded.size() > 120) decoded.clear();
            decoded.put(name, new Object[]{t, b});
            return b;
        }
    }

    /** The cover for the widget: sharp and rounded at `size` px, plus a soft blurred copy for the backdrop. */
    static void saveCover(Context c, Bitmap square, String vid) {
        saveImage(c, "cover.png", rounded(Bitmap.createScaledBitmap(square, 256, 256, true), 28));
        saveImage(c, "fill.png", Bitmap.createScaledBitmap(square, 256, 256, true));
        Bitmap small = Bitmap.createScaledBitmap(square, 10, 10, true);   // the launcher's upscale smooths it into a blur
        saveImage(c, "blur.png", Bitmap.createScaledBitmap(small, 40, 40, true));
        try (FileOutputStream o = new FileOutputStream(file(c, "cover.vid"))) {   // whose cover these are
            o.write(vid.getBytes(java.nio.charset.StandardCharsets.UTF_8));
        } catch (Exception ignored) {
        }
    }

    /** The song the saved cover files belong to ("" if unknown). */
    static String coverVid(Context c) {
        try {
            return new String(java.nio.file.Files.readAllBytes(file(c, "cover.vid").toPath()), java.nio.charset.StandardCharsets.UTF_8);
        } catch (Exception e) {
            return "";
        }
    }

    static Bitmap rounded(Bitmap b, float radiusPx) {
        Bitmap out = Bitmap.createBitmap(b.getWidth(), b.getHeight(), Bitmap.Config.ARGB_8888);
        Paint p = new Paint(Paint.ANTI_ALIAS_FLAG);
        p.setShader(new BitmapShader(b, Shader.TileMode.CLAMP, Shader.TileMode.CLAMP));
        new Canvas(out).drawRoundRect(new RectF(0, 0, b.getWidth(), b.getHeight()), radiusPx, radiusPx, p);
        return out;
    }

    // ------------------------------------------------------------------ rendering

    static void updateAll(Context c) {
        AppWidgetManager m = AppWidgetManager.getInstance(c);
        int[] ids = m.getAppWidgetIds(new ComponentName(c, Widget.class));
        if (ids.length > 0) render(c, m, ids);
    }

    static final SizeF[] SIZES = Build.VERSION.SDK_INT >= 31 ? new SizeF[]{new SizeF(40, 40), new SizeF(110, 110),
            new SizeF(180, 40), new SizeF(180, 150), new SizeF(170, 200)} : null;
    static final int[] LAYOUTS = {R.layout.w_tiny, R.layout.w_square, R.layout.w_strip, R.layout.w_card, R.layout.w_full};

    /** Which of the layouts Android can pick for this widget: for each size it is shown at (portrait, landscape),
     *  the biggest that fits. Building only those (often one) instead of all five saves most of the work. */
    static java.util.Set<Integer> layoutsFor(android.os.Bundle o) {
        java.util.Set<Integer> out = new java.util.TreeSet<>();
        java.util.ArrayList<SizeF> shown = Build.VERSION.SDK_INT >= 31 ? o.getParcelableArrayList(AppWidgetManager.OPTION_APPWIDGET_SIZES) : null;
        if (shown == null || shown.isEmpty()) {
            for (int k = 0; k < LAYOUTS.length; k++) out.add(k);
            return out;
        }
        for (SizeF z : shown) {                            // Android's own rule (RemoteViews.findBestFitLayout):
            int best = -1, smallest = 0;                   // a layout fits if ceil(size) + 1 > its size; of those,
            float bestD = Float.MAX_VALUE;                 // the closest (squared distance); none: the smallest
            int biggest = -1;                              // (and the biggest that fits, in case a launcher differs)
            for (int k = 0; k < SIZES.length; k++) {
                SizeF f = SIZES[k];
                if (f.getWidth() * f.getHeight() < SIZES[smallest].getWidth() * SIZES[smallest].getHeight()) smallest = k;
                if (Math.ceil(z.getWidth()) + 1 > f.getWidth() && Math.ceil(z.getHeight()) + 1 > f.getHeight()) {
                    float dw = z.getWidth() - f.getWidth(), dh = z.getHeight() - f.getHeight(), d = dw * dw + dh * dh;
                    if (d < bestD) { bestD = d; best = k; }
                    if (biggest < 0 || f.getWidth() * f.getHeight() > SIZES[biggest].getWidth() * SIZES[biggest].getHeight()) biggest = k;
                }
            }
            out.add(best >= 0 ? best : smallest);
            if (biggest >= 0) out.add(biggest);
        }
        return out;
    }

    /** Can any widget show the lyric line (the full layout)? Lyric redraws are for those only. */
    static boolean showsLyrics(Context c) {
        if (Build.VERSION.SDK_INT < 31) return false;      // (older Android: the full layout isn't used)
        AppWidgetManager m = AppWidgetManager.getInstance(c);
        for (int id : m.getAppWidgetIds(new ComponentName(c, Widget.class)))
            if (layoutsFor(m.getAppWidgetOptions(id)).contains(4)) return true;
        return false;
    }

    static void render(Context c, AppWidgetManager m, int[] ids) {
        JSONObject s = load(c);
        Images img = new Images(c, s.optString("vid", ""));
        for (int id : ids) {
            RemoteViews v;
            int w = m.getAppWidgetOptions(id).getInt(AppWidgetManager.OPTION_APPWIDGET_MIN_WIDTH, 250);   // dp, portrait
            if (Build.VERSION.SDK_INT >= 31) {
                Map<SizeF, RemoteViews> sizes = new HashMap<>();
                for (int k : layoutsFor(m.getAppWidgetOptions(id)))   // only the ones this widget's sizes can show
                    sizes.put(SIZES[k], build(c, s, img, LAYOUTS[k], w));
                v = new RemoteViews(sizes);
            } else {
                int h = m.getAppWidgetOptions(id).getInt(AppWidgetManager.OPTION_APPWIDGET_MAX_HEIGHT);
                v = build(c, s, img, h < 100 ? (w < 180 ? R.layout.w_tiny : R.layout.w_strip) : w < 180 ? R.layout.w_square : R.layout.w_card, w);
            }
            try {
                m.updateAppWidget(id, v);
            } catch (Exception e) {                        // e.g. too large for the binder: drop the queue art and retry
                img.thumbs.clear();
                img.noThumbs = true;
                m.updateAppWidget(id, build(c, s, img, R.layout.w_card, w));
            }
        }
    }

    /** Images are loaded once per render and the same Bitmap objects are shared by every layout,
     *  so RemoteViews sends each only once. */
    static class Images {
        final Bitmap cover, fill, blur;
        final Map<String, Bitmap> thumbs = new HashMap<>();
        final Context c;
        boolean noThumbs;

        Images(Context c, String vid) {
            this.c = c;
            boolean mine = !vid.isEmpty() && vid.equals(coverVid(c));   // another song's cover: none rather than wrong
            cover = mine ? loadImage(c, "cover.png") : null;
            fill = mine ? loadImage(c, "fill.png") : null;
            blur = mine ? loadImage(c, "blur.png") : null;
        }

        Bitmap thumb(String vid) {
            if (noThumbs || vid.isEmpty()) return null;
            if (!thumbs.containsKey(vid)) thumbs.put(vid, loadImage(c, "t_" + vid + ".png"));
            return thumbs.get(vid);
        }
    }

    static PendingIntent cmd(Context c, String action) {
        Intent i = new Intent(c, HumService.class).setAction(action);
        return PendingIntent.getForegroundService(c, action.hashCode(), i, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
    }

    /** An action about item i (its own PendingIntent: the extra is part of it). */
    static PendingIntent cmdI(Context c, String action, int i) {
        Intent it = new Intent(c, HumService.class).setAction(action).putExtra("i", i);
        return PendingIntent.getForegroundService(c, (action + i).hashCode(), it, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
    }

    static PendingIntent openTermux(Context c) {
        Intent i = c.getPackageManager().getLaunchIntentForPackage("com.termux");
        if (i == null) i = new Intent(Intent.ACTION_MAIN);
        return PendingIntent.getActivity(c, 1, i, PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
    }

    static int accent(JSONObject s) {
        try {
            String a = s.optString("accent", "");
            return a.isEmpty() ? 0xFFE650A0 : Color.parseColor(a);
        } catch (Exception e) {
            return 0xFFE650A0;
        }
    }

    /** Like the Chronometer: 04:05 under an hour, 2:33:11 above. */
    static String clock(double secs) {
        int t = (int) Math.round(secs);
        return t <= 0 ? "" : t >= 3600 ? String.format("%d:%02d:%02d", t / 3600, t / 60 % 60, t % 60) : String.format("%02d:%02d", t / 60, t % 60);
    }

    static String time(double secs) {
        int t = (int) Math.round(secs);
        return t <= 0 ? "" : t >= 3600 ? String.format("%d:%02d:%02d", t / 3600, t / 60 % 60, t % 60) : String.format("%d:%02d", t / 60, t % 60);
    }

    /** The background the user picked (Prefs): the blurred cover, plain dark, or the cover's colour, at an opacity.
     *  The rounded base shape is tinted (keeping its corners); the cover and its shading fade with it. */
    static void background(Context c, JSONObject s, Images img, RemoteViews v, int layout, boolean has, int coverColour) {
        String style = Prefs.style(c);
        int a = Math.round(Prefs.opacity(c) * 2.55f);
        boolean full = layout != R.layout.w_tiny && layout != R.layout.w_square;   // the small ones are all cover
        int base = style.equals("colour") ? darken(coverColour) : 0xFF17121F;
        if (Build.VERSION.SDK_INT >= 31) {
            v.setColorStateList(android.R.id.background, "setBackgroundTintList", ColorStateList.valueOf((base & 0xFFFFFF) | (a << 24)));
        }
        if (full) {
            boolean cover = style.equals("cover") && img.blur != null && has;
            if (cover) v.setImageViewBitmap(R.id.bg, img.blur);
            v.setViewVisibility(R.id.bg, cover ? View.VISIBLE : View.GONE);
            v.setInt(R.id.bg, "setImageAlpha", a);
            v.setViewVisibility(R.id.scrim, cover ? View.VISIBLE : View.GONE);
            v.setInt(R.id.scrim, "setImageAlpha", a);
        } else {
            v.setInt(R.id.scrim, "setImageAlpha", Math.max(a, 120));   // keep the text over the cover readable
        }
    }

    static int darken(int c) {
        float[] hsv = new float[3];
        Color.colorToHSV(c, hsv);
        hsv[2] = Math.min(hsv[2], 0.32f);
        hsv[1] = Math.min(hsv[1], 0.75f);
        return Color.HSVToColor(hsv);
    }

    /** Only one line can scroll (the focused one): the title, unless it fits and the artist doesn't. */
    static int variant(Context c, JSONObject s, int layout, int widthDp) {
        int text;                                          // the text column's width in dp, per layout
        float ts, as;                                      // title and artist sizes in sp
        if (layout == R.layout.w_full) { text = widthDp - 160; ts = 16; as = 13; }      // the song's ⤓ takes 44dp
        else if (layout == R.layout.w_card) { text = widthDp - 166; ts = 17; as = 13; }
        else if (layout == R.layout.w_strip) { text = widthDp - 202; ts = 14; as = 12; }
        else if (layout == R.layout.w_square) { text = widthDp - 78; ts = 15; as = 12; }
        else return layout;
        if (s.optBoolean("account") && (layout == R.layout.w_full || layout == R.layout.w_card)) text -= 36;   // the ♥
        String[] ta = names(s, layout == R.layout.w_square);
        android.util.DisplayMetrics dm = c.getResources().getDisplayMetrics();
        float room = android.util.TypedValue.applyDimension(android.util.TypedValue.COMPLEX_UNIT_DIP, text, dm);
        Paint p = new Paint();
        p.setTypeface(android.graphics.Typeface.create("sans-serif-medium", android.graphics.Typeface.NORMAL));
        p.setTextSize(android.util.TypedValue.applyDimension(android.util.TypedValue.COMPLEX_UNIT_SP, ts, dm));
        boolean titleFits = p.measureText(ta[0]) <= room;
        p.setTypeface(android.graphics.Typeface.DEFAULT);
        p.setTextSize(android.util.TypedValue.applyDimension(android.util.TypedValue.COMPLEX_UNIT_SP, as, dm));
        if (!titleFits || p.measureText(ta[1]) <= room) return layout;
        return layout == R.layout.w_full ? R.layout.w_full_a : layout == R.layout.w_card ? R.layout.w_card_a
                : layout == R.layout.w_strip ? R.layout.w_strip_a : R.layout.w_square_a;
    }

    static RemoteViews build(Context c, JSONObject s, Images img, int layout, int widthDp) {
        RemoteViews v = new RemoteViews(c.getPackageName(), variant(c, s, layout, widthDp));
        boolean has = !s.optString("vid", "").isEmpty();
        boolean live = s.optBoolean("connected", false);
        boolean playing = has && live && s.optBoolean("playing", false);
        int accent = Prefs.accent(c) ? accent(s) : 0xFFFFFFFF;

        // text: the track, or what to do when there is none
        if (layout != R.layout.w_tiny) {
            String[] ta = names(s, layout == R.layout.w_square);
            v.setTextViewText(R.id.title, has ? ta[0] : "hum");
            v.setTextViewText(R.id.artist, has ? ta[1] : live ? "Nothing playing" : "Start hum in Termux");
            v.setTextColor(R.id.artist, has ? lighten(accent) : 0x99FFFFFF);
        }
        if (layout == R.layout.w_card || layout == R.layout.w_full) {
            int idx = s.optInt("index", -1), count = s.optInt("count", 0);
            if (layout == R.layout.w_card) {
                String album = s.optString("album", "");
                v.setTextViewText(R.id.album, album);
                v.setViewVisibility(R.id.album, album.isEmpty() ? View.GONE : View.VISIBLE);
                String dl = s.optString("dl_label", "");
                v.setTextViewText(R.id.label, !dl.isEmpty() ? "hum · " + dl : !live ? "hum · paused" : count > 0 && idx >= 0 ? "hum · " + (idx + 1) + " of " + count : "hum");
            } else {
                v.setTextViewText(R.id.label, count > 0 && idx >= 0 ? (idx + 1) + " / " + count : "");
            }
            double dur = s.optDouble("duration", 0), pos = s.optDouble("position", 0);
            v.setProgressBar(R.id.progress, 1000, dur > 0 ? (int) (1000 * Math.min(1, pos / dur)) : 0, false);
            if (Build.VERSION.SDK_INT >= 31) {
                v.setColorStateList(R.id.progress, "setProgressTintList", ColorStateList.valueOf(accent));
            }
            // elapsed | total: a Chronometer counts by itself, so no update a second is needed. Its base is when
            // the song would have started: the state's arrival time ("at") minus the position it carried.
            long now = SystemClock.elapsedRealtime(), at = s.optLong("at", 0);
            long base = (playing && at > 0 && at <= now ? at : now) - (long) (pos * 1000);
            v.setChronometer(R.id.elapsed, base, null, playing);
            v.setViewVisibility(R.id.elapsed, has ? View.VISIBLE : View.INVISIBLE);
            // the total, or the sleep timer (a moon and "29m") in the cover's colour; a tap cycles it (off 15 30 60 song)
            String sleep = s.optString("sleep", "");
            // (the label's "⏾" is not in the phone's font: a moon icon before the minutes instead)
            String mins = sleep.replaceFirst("^\\S+\\s*", "");
            v.setTextViewText(R.id.total, !sleep.isEmpty() ? mins : has ? clock(dur) : "");
            v.setTextColor(R.id.total, !sleep.isEmpty() ? lighten(accent) : 0xA6FFFFFF);
            v.setTextViewCompoundDrawablesRelative(R.id.total, !sleep.isEmpty() ? R.drawable.w_sleep : 0, 0, 0, 0);
            v.setOnClickPendingIntent(R.id.total, cmd(c, "sleep"));
            // the line of the lyrics being sung (timed lyrics only), between the clock and the list
            String lyr = has ? s.optString("lyric", "") : "";
            if (layout == R.layout.w_full) {
                v.setViewVisibility(R.id.lyric, lyr.isEmpty() ? View.GONE : View.VISIBLE);
                v.setTextViewText(R.id.lyric, lyr);
                v.setTextColor(R.id.lyric, lighten(accent));
            }
            // playing the saved copy from Music/hum, not the stream: a small pin before the clock
            boolean off = has && s.optBoolean("offline");
            v.setViewVisibility(R.id.offline, off ? View.VISIBLE : View.GONE);
            if (off) v.setInt(R.id.offline, "setColorFilter", lighten(accent));

            // ⤓ this song, by its name (not by the list: it is about what plays). While it downloads a ring fills
            // around the arrow, the percentage under it; ✓ once saved. A chapter's ring is in its row when the
            // Chapters list shows, else here.
            JSONObject d = s.optJSONObject("download");
            JSONArray chl = s.optJSONArray("chapters");
            boolean listCh = layout == R.layout.w_full && has && chl != null && chl.length() > 0 && Prefs.list(c).equals("chapters");
            boolean mine = d != null && d.optString("vid").equals(s.optString("vid")) && (d.optInt("i", -1) < 0 || !listCh);
            boolean saved = s.optBoolean("saved");
            boolean fetching = mine && "fetching".equals(d.optString("stage"));
            v.setViewVisibility(R.id.dl_box, has && live ? View.VISIBLE : View.GONE);
            // a tap on a ring calls off what it shows: a chapter's ring up here is that chapter's, not the song's
            int dlI = mine ? d.optInt("i", -1) : -1;
            v.setOnClickPendingIntent(R.id.dl_box, dlI >= 0 ? cmdI(c, "chapter-download", dlI) : cmd(c, "download"));
            // ♥ this song on YouTube Music (signed in only): filled, in the cover's colour, once liked
            boolean liked = s.optBoolean("liked");
            v.setViewVisibility(R.id.like_box, has && live && s.optBoolean("account") ? View.VISIBLE : View.GONE);
            v.setOnClickPendingIntent(R.id.like_box, cmd(c, "like"));
            v.setImageViewResource(R.id.like, liked ? R.drawable.w_heart : R.drawable.w_heart_off);
            v.setInt(R.id.like, "setColorFilter", liked ? lighten(accent) : 0xFFFFFFFF);
            v.setInt(R.id.like, "setImageAlpha", liked ? 255 : 170);
            v.setContentDescription(R.id.like_box, liked ? "Liked: tap to take the like back" : "Like this song");
            v.setImageViewResource(R.id.dl, saved && !mine ? R.drawable.w_check : R.drawable.w_download);
            v.setInt(R.id.dl, "setColorFilter", mine || saved ? lighten(accent) : 0xFFFFFFFF);
            v.setInt(R.id.dl, "setImageAlpha", mine || saved ? 255 : 170);
            v.setViewVisibility(R.id.dl_ring, mine ? View.VISIBLE : View.GONE);
            v.setViewVisibility(R.id.dl_pct, mine ? View.VISIBLE : View.GONE);
            if (mine) {
                v.setProgressBar(R.id.dl_ring, 100, fetching ? Math.max(3, d.optInt("pct")) : 100, false);
                if (Build.VERSION.SDK_INT >= 31) v.setColorStateList(R.id.dl_ring, "setProgressTintList", ColorStateList.valueOf(lighten(accent)));
                v.setTextViewText(R.id.dl_pct, fetching ? d.optInt("pct") + "%" : "…");     // … : tagging, a second
            }
        }

        // images
        if (img.cover != null && has) {
            if (layout == R.layout.w_tiny || layout == R.layout.w_square) v.setImageViewBitmap(R.id.cover_fill, img.fill);
            else v.setImageViewBitmap(R.id.cover, img.cover);
        }
        background(c, s, img, v, layout, has, accent(s));

        // controls: the play disc wears the cover's colour
        v.setInt(R.id.play_bg, "setColorFilter", accent);
        v.setImageViewResource(R.id.play_icon, playing ? R.drawable.w_pause : R.drawable.w_play);
        v.setOnClickPendingIntent(R.id.play, cmd(c, "toggle"));
        if (layout != R.layout.w_tiny && layout != R.layout.w_square) {
            v.setOnClickPendingIntent(R.id.prev, cmd(c, "prev"));
            v.setOnClickPendingIntent(R.id.next, cmd(c, "next"));
        }
        if (layout == R.layout.w_card || layout == R.layout.w_full) {     // ∞ radio autoplay, ⟲ repeat: lit when on
            v.setOnClickPendingIntent(R.id.auto, cmd(c, "autoplay"));
            v.setOnClickPendingIntent(R.id.loop, cmd(c, "loop"));
            v.setInt(R.id.auto, "setColorFilter", s.optBoolean("autoplay") ? lighten(accent) : 0x80FFFFFF);
            String lm = loopMode(s);
            v.setImageViewResource(R.id.loop, loopIcon(lm));
            v.setInt(R.id.loop, "setColorFilter", lm.equals("off") ? 0x80FFFFFF : lighten(accent));
        }
        if (layout != R.layout.w_tiny) v.setOnClickPendingIntent(R.id.body, openTermux(c));
        else v.setOnClickPendingIntent(android.R.id.background, cmd(c, "toggle"));

        if (layout == R.layout.w_full) {
            JSONArray chs = s.optJSONArray("chapters");
            boolean hasCh = has && chs != null && chs.length() > 0;
            JSONArray lib = s.optJSONArray("library");
            boolean hasLib = lib != null && lib.length() > 0;
            JSONArray yours = s.optJSONArray("yours");
            boolean hasYours = yours != null && yours.length() > 0;
            String want = Prefs.list(c);
            boolean showYours = hasYours && want.equals("yours");
            boolean showSaved = !showYours && hasLib && want.equals("saved");
            boolean showCh = !showSaved && !showYours && hasCh && want.equals("chapters");
            if (showYours) yours(c, yours, img, v);
            else if (showSaved) saved(c, lib, img, v);
            else if (showCh) chapters(c, s, chs, v, accent);
            else queue(c, s, img, v);
            // the list's tabs: UP NEXT | CHAPTERS (when the video has them) | SAVED (when something is); the counter
            // follows the list
            boolean showQ = !showSaved && !showCh && !showYours;
            v.setViewVisibility(R.id.tab_chapters, hasCh ? View.VISIBLE : View.GONE);
            v.setViewVisibility(R.id.tab_saved, hasLib ? View.VISIBLE : View.GONE);
            v.setViewVisibility(R.id.tab_yours, hasYours ? View.VISIBLE : View.GONE);
            v.setTextColor(R.id.tab_yours, showYours ? lighten(accent) : 0x59FFFFFF);
            v.setOnClickPendingIntent(R.id.tab_yours, cmd(c, "list-yours"));
            int on = lighten(accent), off = 0x59FFFFFF;    // the open tab in the cover's colour: clear on any wallpaper
            v.setTextColor(R.id.tab_queue, showQ ? on : off);
            v.setTextColor(R.id.tab_chapters, showCh ? on : off);
            v.setTextColor(R.id.tab_saved, showSaved ? on : off);
            v.setOnClickPendingIntent(R.id.tab_queue, cmd(c, "list-queue"));
            v.setOnClickPendingIntent(R.id.tab_chapters, cmd(c, "list-chapters"));
            v.setOnClickPendingIntent(R.id.tab_saved, cmd(c, "list-saved"));
            if (showCh) v.setTextViewText(R.id.label, s.optInt("chapter", -1) >= 0 ? (s.optInt("chapter") + 1) + " / " + chs.length() : chs.length() + "");
            if (showSaved) v.setTextViewText(R.id.label, lib.length() + "");
            if (showYours) v.setTextViewText(R.id.label, "");
            if (hasCh || hasLib || hasYours) v.setViewVisibility(R.id.upnext, View.VISIBLE);
            // save all on Up next: save what plays from now on; while it runs, a tap stops it
            JSONArray b = s.optJSONArray("batch");
            boolean running = b != null && b.length() == 2;
            int left = s.has("to_save") ? s.optInt("to_save") : s.optInt("count") > 1 ? 2 : 0;   // songs up next not saved
            v.setViewVisibility(R.id.q_dl, has && (running || (showQ && left > 0)) ? View.VISIBLE : View.GONE);
            // short, so three tabs, it and the counter fit: "⤓ 12" (songs up next to save), "■ 3/12" while saving
            v.setTextViewText(R.id.q_dl, running ? "■ " + b.optInt(0) + "/" + b.optInt(1) : s.has("to_save") ? left + "" : "ALL");
            v.setTextViewCompoundDrawablesRelative(R.id.q_dl, running ? 0 : R.drawable.w_save_all, 0, 0, 0);
            v.setTextColor(R.id.q_dl, running ? lighten(accent) : 0x99FFFFFF);
            v.setOnClickPendingIntent(R.id.q_dl, cmd(c, "queue-download"));
            v.setContentDescription(R.id.q_dl, running            // (what a tap does, for TalkBack)
                    ? "Stop saving: " + b.optInt(0) + " of " + b.optInt(1) + " saved"
                    : s.has("to_save") ? "Save the " + left + " songs up next" : "Save everything up next");
        }
        return v;
    }

    /** Title and subtitle: the subtitle is the chapter playing ("4/12 · Name") when the video has chapters. */
    static String[] names(JSONObject s) {
        return names(s, false);
    }

    /** small: the small squares, where only the (scrolling) title line has room: the chapter's name goes
     *  there, and "14/40" under it; the cover already says which video. */
    static String[] names(JSONObject s, boolean small) {
        String[] ta = feat(s.optString("title"), s.optString("artist"));
        String ch = s.optString("chapter_label", "");
        if (!ch.isEmpty()) {
            int dot = ch.indexOf(" · ");
            if (small && dot >= 0) return new String[]{ch.substring(dot + 3), ch.substring(0, dot)};
            ta[1] = ch;
        }
        return ta;
    }

    /** off, chapter or track; older hum sends only the loop flag. */
    static String loopMode(JSONObject s) {
        String m = s.optString("loop_mode", "");
        return m.isEmpty() ? (s.optBoolean("loop") ? "track" : "off") : m;
    }

    static int loopIcon(String mode) {
        return mode.equals("chapter") ? R.drawable.w_loop_ch : mode.equals("track") ? R.drawable.w_loop : R.drawable.w_loop_off;
    }

    /** The chapters of the video: tap one to play it, its ⟲ to loop it. The list opens on the chapter playing. */
    static void chapters(Context c, JSONObject s, JSONArray chs, RemoteViews v, int accent) {
        int cur = s.optInt("chapter", -1);
        boolean looping = loopMode(s).equals("chapter");
        int lit = lighten(accent);
        JSONObject dl = s.optJSONObject("download");       // the chapter being saved, if any: a line under its name
        Set<Integer> savedCh = new HashSet<>();               // chapters already in Music/hum: ✓
        JSONArray sc = s.optJSONArray("saved_ch");
        for (int k = 0; sc != null && k < sc.length(); k++) savedCh.add(sc.optInt(k));
        RemoteViews.RemoteCollectionItems.Builder items = new RemoteViews.RemoteCollectionItems.Builder().setHasStableIds(true);
        int from = Math.max(0, Math.min(cur - 2, chs.length() - CHAPTERS_MAX)), n = 0;
        for (int k = from; k < chs.length() && n < CHAPTERS_MAX; k++, n++) {
            JSONObject ch = chs.optJSONObject(k);
            if (ch == null) continue;
            boolean now = k == cur;
            RemoteViews row = new RemoteViews(c.getPackageName(), R.layout.w_chrow);
            row.setTextViewText(R.id.row_num, now ? "▶" : String.valueOf(k + 1));
            row.setTextColor(R.id.row_num, now ? lit : 0x77FFFFFF);
            String[] sb = credit(ch.optString("title"));   // "Song - Artist" (the usual mix tracklist): two lines
            String name = sb[0], by = sb[1];
            row.setTextViewText(R.id.row_title, name);
            row.setTextColor(R.id.row_title, now ? lit : 0xFFFFFFFF);
            row.setTextViewText(R.id.row_artist, by);
            row.setViewVisibility(R.id.row_artist, by.isEmpty() ? View.GONE : View.VISIBLE);
            String at = time(ch.optDouble("start", 0));
            row.setTextViewText(R.id.row_time, at.isEmpty() ? "0:00" : at);
            row.setInt(R.id.row_loop, "setColorFilter", now && looping ? lit : 0xFFFFFFFF);
            row.setInt(R.id.row_loop, "setImageAlpha", now && looping ? 255 : 80);   // faint until it loops
            row.setOnClickFillInIntent(R.id.row, new Intent().putExtra("kind", "chapter").putExtra("i", k));
            row.setOnClickFillInIntent(R.id.row_loop, new Intent().putExtra("kind", "loop-chapter").putExtra("i", k));
            row.setOnClickFillInIntent(R.id.row_dl_box, new Intent().putExtra("kind", "download-chapter").putExtra("i", k));
            boolean saving = dl != null && dl.optInt("i", -1) == k && dl.optString("vid").equals(s.optString("vid"));
            boolean done = !saving && savedCh.contains(k);
            row.setImageViewResource(R.id.row_dl, done ? R.drawable.w_check : R.drawable.w_download);
            row.setInt(R.id.row_dl, "setImageAlpha", saving || done ? 255 : 80);
            row.setInt(R.id.row_dl, "setColorFilter", saving || done ? lit : 0xFFFFFFFF);
            row.setViewVisibility(R.id.row_ring, saving ? View.VISIBLE : View.GONE);   // a ring fills around its ⤓
            if (saving) {
                row.setProgressBar(R.id.row_ring, 100, "fetching".equals(dl.optString("stage")) ? Math.max(3, dl.optInt("pct")) : 100, false);
                if (Build.VERSION.SDK_INT >= 31) row.setColorStateList(R.id.row_ring, "setProgressTintList", ColorStateList.valueOf(lit));
            }
            items.addItem(1000 + k, row);
        }
        v.setRemoteAdapter(R.id.queue, items.setViewTypeCount(2).build());
        v.setPendingIntentTemplate(R.id.queue, rowTemplate(c));
        // Android scrolls just far enough to show the row asked for, at the bottom edge when it scrolls down:
        // ask for the one after, so the chapter playing sits in view with the next below it
        if (cur >= 0) v.setScrollPosition(R.id.queue, Math.min(n - 1, cur - from + 1));
    }

    /** One template for every list row; the row's fill-in says what it is (kind) and which (i). */
    static PendingIntent rowTemplate(Context c) {
        Intent tpl = new Intent(c, HumService.class).setAction("row");
        return PendingIntent.getForegroundService(c, 7, tpl, PendingIntent.FLAG_MUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);
    }

    /** The SAVED list: the songs in Music/hum, newest first; a tap plays them all from that one, offline. */
    static void saved(Context c, JSONArray lib, Images img, RemoteViews v) {
        RemoteViews.RemoteCollectionItems.Builder items = new RemoteViews.RemoteCollectionItems.Builder().setHasStableIds(true);
        for (int k = 0; k < lib.length() && k < SAVED_MAX; k++) {
            JSONObject t = lib.optJSONObject(k);
            if (t == null) continue;
            RemoteViews row = new RemoteViews(c.getPackageName(), R.layout.w_row);
            String[] ta = feat(t.optString("title"), t.optString("artist"));
            row.setTextViewText(R.id.row_title, ta[0]);
            row.setTextViewText(R.id.row_artist, ta[1]);
            row.setTextViewText(R.id.row_time, time(t.optDouble("duration", 0)));
            Bitmap th = img.thumb(t.optString("vid", ""));
            if (th != null) row.setImageViewBitmap(R.id.thumb, th);
            else row.setImageViewResource(R.id.thumb, R.mipmap.ic_launcher);
            row.setOnClickFillInIntent(R.id.row, new Intent().putExtra("kind", "play-saved").putExtra("i", t.optInt("i", k)).putExtra("vid", t.optString("vid", "")));
            items.addItem(1000 + k, row);
        }
        v.setRemoteAdapter(R.id.queue, items.setViewTypeCount(2).build());
        v.setPendingIntentTemplate(R.id.queue, rowTemplate(c));
    }

    /** YOURS: your YouTube Music (signed in): the radio from your likes, liked songs, your playlists and albums.
     *  A tap plays it. */
    static void yours(Context c, JSONArray list, Images img, RemoteViews v) {
        RemoteViews.RemoteCollectionItems.Builder items = new RemoteViews.RemoteCollectionItems.Builder().setHasStableIds(true);
        for (int k = 0; k < list.length() && k < YOURS_MAX; k++) {
            JSONObject t = list.optJSONObject(k);
            if (t == null) continue;
            RemoteViews row = new RemoteViews(c.getPackageName(), R.layout.w_row);
            row.setTextViewText(R.id.row_title, t.optString("title"));
            row.setTextViewText(R.id.row_artist, t.optString("sub"));
            row.setTextViewText(R.id.row_time, "");
            Bitmap th = img.thumb(thumbKey(t));
            if (th != null) row.setImageViewBitmap(R.id.thumb, th);
            else row.setImageViewResource(R.id.thumb, R.mipmap.ic_launcher);
            row.setOnClickFillInIntent(R.id.row, new Intent().putExtra("kind", "play-yours").putExtra("i", k)
                    .putExtra("type", t.optString("type")).putExtra("id", t.optString("id")));
            items.addItem(5000 + k, row);
        }
        v.setRemoteAdapter(R.id.queue, items.setViewTypeCount(2).build());
        v.setPendingIntentTemplate(R.id.queue, rowTemplate(c));
    }

    /** The thumb file of a YOURS row: by its id (a playlist's or album's cover comes from its own address). */
    static String thumbKey(JSONObject t) {
        return "y" + t.optString("id").replaceAll("[^A-Za-z0-9_-]", "");
    }

    static void queue(Context c, JSONObject s, Images img, RemoteViews v) {
        JSONArray q = s.optJSONArray("queue");
        RemoteViews.RemoteCollectionItems.Builder items = new RemoteViews.RemoteCollectionItems.Builder().setHasStableIds(true);
        int n = 0;
        if (q != null) {
            for (int k = 1; k < q.length() && n < QUEUE_MAX; k++, n++) {   // item 0 is the current track
                JSONObject t = q.optJSONObject(k);
                if (t == null) continue;
                RemoteViews row = new RemoteViews(c.getPackageName(), R.layout.w_row);
                String[] ta = feat(t.optString("title"), t.optString("artist"));
                row.setTextViewText(R.id.row_title, ta[0]);
                row.setTextViewText(R.id.row_artist, ta[1]);
                row.setTextViewText(R.id.row_time, time(t.optDouble("duration", 0)));
                Bitmap th = img.thumb(t.optString("vid", ""));
                if (th != null) row.setImageViewBitmap(R.id.thumb, th);
                else row.setImageViewResource(R.id.thumb, R.mipmap.ic_launcher);
                row.setOnClickFillInIntent(R.id.row, new Intent().putExtra("kind", "play-index").putExtra("i", t.optInt("i", -1)).putExtra("vid", t.optString("vid", "")));
                items.addItem(t.optInt("i", k), row);
            }
        }
        v.setViewVisibility(R.id.upnext, n > 0 ? View.VISIBLE : View.GONE);
        v.setRemoteAdapter(R.id.queue, items.setViewTypeCount(2).build());
        v.setPendingIntentTemplate(R.id.queue, rowTemplate(c));
    }

    static final java.util.regex.Pattern FEAT = java.util.regex.Pattern.compile("\\s*[(\\[](?:feat\\.?|ft\\.?|featuring)\\s+([^)\\]]+)[)\\]]", java.util.regex.Pattern.CASE_INSENSITIVE);

    /** "Teardrop (feat. Elizabeth Fraser)" by "Massive Attack" -> "Teardrop" by "Massive Attack, Elizabeth Fraser":
     *  the title fits, and nothing is lost. */
    /** A mix's chapter name "Song - Artist" (or with –, —) as {song, artist}; else {name, ""}. Like hum's split_song. */
    static String[] credit(String name) {
        for (String d : new String[]{" - ", " – ", " — "}) {
            int i = name.indexOf(d);
            if (i > 0 && i < name.length() - d.length()) return new String[]{name.substring(0, i).trim(), name.substring(i + d.length()).trim()};
        }
        return new String[]{name, ""};
    }

    static String[] feat(String title, String artist) {
        java.util.regex.Matcher m = FEAT.matcher(title);
        if (!m.find()) return new String[]{title, artist};
        String guest = m.group(1).trim();
        String t = (title.substring(0, m.start()) + title.substring(m.end())).trim();
        String a = artist.toLowerCase().contains(guest.toLowerCase()) ? artist : artist.isEmpty() ? guest : artist + ", " + guest;
        return new String[]{t.isEmpty() ? title : t, a};
    }

    /** The accent lifted towards white so it reads as text on the dark backdrop. */
    static int lighten(int c) {
        int r = Color.red(c), g = Color.green(c), b = Color.blue(c);
        return Color.rgb(r + (255 - r) / 4, g + (255 - g) / 4, b + (255 - b) / 4);
    }
}
