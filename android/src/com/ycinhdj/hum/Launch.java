package com.ycinhdj.hum;

import android.app.Activity;
import android.content.Intent;
import android.os.Bundle;

/** Invisible: starts the media service (allowed because an activity is in front), then goes away. */
public class Launch extends Activity {
    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        startForegroundService(new Intent(this, HumService.class));
        finish();
        overridePendingTransition(0, 0);
    }
}
