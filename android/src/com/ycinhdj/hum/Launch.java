package com.ycinhdj.hum;

import android.app.Activity;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.Bundle;

/** Invisible: starts the media service (allowed because an activity is in front), then goes away.
 *  The first time, it also asks for notifications (Android 13+): the media card needs none, but the
 *  Chapters notification under it does. Asked once; the answer is the user's. */
public class Launch extends Activity {
    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        String key = getIntent().getStringExtra("key");    // from hum: what it pairs with this app by
        if (key != null && key.matches("[0-9a-f]{64}")) Prefs.setKey(this, key);
        startForegroundService(new Intent(this, HumService.class));
        String login = getIntent().getStringExtra("login");  // `hum login`: the sign-in page; renew: quietly
        if ("start".equals(login)) startActivity(new Intent(this, Login.class));
        else if ("renew".equals(login)) startForegroundService(new Intent(this, HumService.class).setAction("login-renew"));
        if (Build.VERSION.SDK_INT >= 33
                && checkSelfPermission("android.permission.POST_NOTIFICATIONS") != PackageManager.PERMISSION_GRANTED
                && !Prefs.p(this).getBoolean("asked_notify", false)) {
            Prefs.p(this).edit().putBoolean("asked_notify", true).apply();
            requestPermissions(new String[]{"android.permission.POST_NOTIFICATIONS"}, 1);
            return;                                        // finish once answered
        }
        done();
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] perms, int[] res) {
        done();
    }

    void done() {
        finish();
        overridePendingTransition(0, 0);
    }
}
