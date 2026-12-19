package com.ycinhdj.hum;

import android.app.Activity;
import android.appwidget.AppWidgetManager;
import android.content.Intent;
import android.graphics.Color;
import android.graphics.drawable.GradientDrawable;
import android.os.Bundle;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.View;
import android.view.ViewGroup;
import android.widget.Button;
import android.widget.FrameLayout;
import android.widget.LinearLayout;
import android.widget.RadioButton;
import android.widget.RadioGroup;
import android.widget.RemoteViews;
import android.widget.ScrollView;
import android.widget.SeekBar;
import android.widget.Switch;
import android.widget.TextView;

/**
 * The widget's settings (long-press the widget, Settings): background (cover, dark, colour), opacity and
 * accent colours. The wallpaper shows through this screen, under a live preview of the real widget.
 */
public class WidgetSettings extends Activity {
    FrameLayout preview;

    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        int id = getIntent().getIntExtra(AppWidgetManager.EXTRA_APPWIDGET_ID, AppWidgetManager.INVALID_APPWIDGET_ID);
        setResult(RESULT_OK, new Intent().putExtra(AppWidgetManager.EXTRA_APPWIDGET_ID, id));   // nothing to cancel

        LinearLayout col = new LinearLayout(this);
        col.setOrientation(LinearLayout.VERTICAL);
        col.setPadding(dp(20), dp(48), dp(20), dp(24));

        preview = new FrameLayout(this);
        col.addView(preview, new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, dp(190)));

        LinearLayout panel = new LinearLayout(this);
        panel.setOrientation(LinearLayout.VERTICAL);
        panel.setPadding(dp(20), dp(18), dp(20), dp(18));
        GradientDrawable bg = new GradientDrawable();
        bg.setColor(0xEE17121F);
        bg.setCornerRadius(dp(28));
        panel.setBackground(bg);
        LinearLayout.LayoutParams pl = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        pl.topMargin = dp(20);
        col.addView(panel, pl);

        panel.addView(heading("Background"));
        RadioGroup styles = new RadioGroup(this);
        styles.setOrientation(RadioGroup.HORIZONTAL);
        String[][] opts = {{"cover", "Cover"}, {"dark", "Dark"}, {"colour", "Colour"}};
        for (int i = 0; i < opts.length; i++) {
            RadioButton r = new RadioButton(this);
            r.setId(100 + i);
            r.setText(opts[i][1]);
            r.setTextColor(Color.WHITE);
            r.setChecked(opts[i][0].equals(Prefs.style(this)));
            styles.addView(r, new RadioGroup.LayoutParams(0, ViewGroup.LayoutParams.WRAP_CONTENT, 1));
        }
        styles.setOnCheckedChangeListener((g, checked) -> set("style", opts[checked - 100][0]));
        panel.addView(styles);

        TextView opLabel = heading("Opacity · " + Prefs.opacity(this) + "%");
        panel.addView(opLabel);
        SeekBar op = new SeekBar(this);
        op.setMax(100);
        op.setProgress(Prefs.opacity(this));
        op.setOnSeekBarChangeListener(new SeekBar.OnSeekBarChangeListener() {
            @Override public void onProgressChanged(SeekBar s, int v, boolean user) {
                opLabel.setText("Opacity · " + v + "%");
                Prefs.p(WidgetSettings.this).edit().putInt("opacity", v).apply();
                refresh(false);
            }
            @Override public void onStartTrackingTouch(SeekBar s) { }
            @Override public void onStopTrackingTouch(SeekBar s) { refresh(true); }
        });
        panel.addView(op);

        Switch acc = new Switch(this);
        acc.setText("Colours from the cover");
        acc.setTextColor(Color.WHITE);
        acc.setTextSize(15);
        acc.setChecked(Prefs.accent(this));
        acc.setPadding(0, dp(14), 0, dp(4));
        acc.setOnCheckedChangeListener((s, on) -> {
            Prefs.p(this).edit().putBoolean("accent", on).apply();
            refresh(true);
        });
        panel.addView(acc);

        Button done = new Button(this);
        done.setText("Done");
        done.setOnClickListener(v -> finish());
        LinearLayout.LayoutParams dl = new LinearLayout.LayoutParams(ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        dl.gravity = Gravity.END;
        dl.topMargin = dp(12);
        col.addView(done, dl);

        ScrollView sv = new ScrollView(this);
        sv.addView(col);
        setContentView(sv);
        refresh(false);
    }

    void set(String key, String value) {
        Prefs.p(this).edit().putString(key, value).apply();
        refresh(true);
    }

    /** Redraw the preview from the real widget layout; push to the home screen when `widgets`. */
    void refresh(boolean widgets) {
        org.json.JSONObject st = Widget.load(this);
        RemoteViews rv = Widget.build(this, st, new Widget.Images(this, st.optString("vid", "")), R.layout.w_card, 320);
        preview.removeAllViews();
        View v = rv.apply(this, preview);
        preview.addView(v);
        View shield = new View(this);                       // the preview is for looking: taps must not play/skip
        shield.setClickable(true);
        preview.addView(shield, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        if (widgets) Widget.updateAll(this);
    }

    @Override
    protected void onPause() {
        super.onPause();
        Widget.updateAll(this);
    }

    TextView heading(String t) {
        TextView v = new TextView(this);
        v.setText(t);
        v.setTextColor(0xB3FFFFFF);
        v.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        v.setPadding(0, dp(10), 0, dp(6));
        return v;
    }

    int dp(int v) {
        return Math.round(v * getResources().getDisplayMetrics().density);
    }
}
