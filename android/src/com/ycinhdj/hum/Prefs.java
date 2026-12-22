package com.ycinhdj.hum;

import android.content.Context;
import android.content.SharedPreferences;

/** The widget's look, chosen in WidgetSettings: one set for all hum widgets. */
final class Prefs {
    static SharedPreferences p(Context c) {
        return c.getSharedPreferences("look", 0);
    }

    /** cover (the blurred cover), dark, or colour (the cover's colour, darkened). */
    static String style(Context c) {
        return p(c).getString("style", "cover");
    }

    /** 0 (see-through) .. 100 (solid). */
    static int opacity(Context c) {
        return p(c).getInt("opacity", 100);
    }

    /** Colour the artist and buttons from the cover, or keep them white. */
    static boolean accent(Context c) {
        return p(c).getBoolean("accent", true);
    }

    /** The full widget's list: "chapters" (when the video has them) or "queue". */
    static String list(Context c) {
        return p(c).getString("list", "chapters");
    }

    /** The key hum shares with this app (handed over by `am start ... --es key`), "" before the first start. */
    static String key(Context c) {
        return c.getSharedPreferences("pair", 0).getString("key", "");
    }

    static void setKey(Context c, String k) {
        c.getSharedPreferences("pair", 0).edit().putString("key", k).commit();
    }

    static void setList(Context c, String v) {
        p(c).edit().putString("list", v).apply();
    }
}
