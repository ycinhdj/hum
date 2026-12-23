package com.ycinhdj.hum;

import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.os.Bundle;
import android.webkit.CookieManager;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Toast;

/** `hum login` on the phone: Google's own sign-in page, then YouTube Music. Once music.youtube.com is open and
 *  signed in, its cookies go to the hum daemon (through HumService's paired connection) and this closes. Signed in
 *  already (the page remembers): it closes at once. The cookies stay in this app's own storage, nowhere else. */
public class Login extends Activity {
    static final String START = "https://accounts.google.com/ServiceLogin?continue=https%3A%2F%2Fmusic.youtube.com";
    static final String MUSIC = "https://music.youtube.com";
    WebView web;
    boolean sent;

    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        web = new WebView(this);
        setup(web);
        web.setWebViewClient(new WebViewClient() {
            @Override
            public void onPageFinished(WebView v, String url) {
                tell(url);
                check();
            }

            @Override
            public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
                String sch = r.getUrl().getScheme();     // web pages stay here; links meant for apps (intent:,
                return !("https".equals(sch) || "http".equals(sch));   // YouTube's app links) go nowhere
            }
        });
        setContentView(web);
        Toast.makeText(this, "hum: sign in to YouTube Music", Toast.LENGTH_SHORT).show();
        web.loadUrl(START);
    }

    static void setup(WebView w) {
        WebSettings s = w.getSettings();
        s.setJavaScriptEnabled(true);                      // (Google's sign-in needs it)
        s.setDomStorageEnabled(true);
        CookieManager.getInstance().setAcceptCookie(true);
        CookieManager.getInstance().setAcceptThirdPartyCookies(w, true);
    }

    final android.os.Handler main = new android.os.Handler(android.os.Looper.getMainLooper());
    boolean handedOff;

    /** Every second while open: signed in to YouTube Music? Then hand the cookies over (once) and close. Signed in
     *  to Google but not yet to YouTube: go through YouTube's own sign-in hand-off, which sets its cookies. */
    void check() {
        if (sent || isFinishing()) return;
        String c = cookies();
        if (c != null) {
            sent = true;
            give(this, c, false);
            Toast.makeText(this, "hum: signed in, checking with YouTube Music…", Toast.LENGTH_SHORT).show();
            finish();
            return;
        }
        String g = CookieManager.getInstance().getCookie("https://accounts.google.com");
        String at = web.getUrl();
        if (!handedOff && g != null && g.contains("SAPISID=") && at != null && !at.contains("accounts.google.com")) {
            handedOff = true;                              // (Google is done with us: YouTube's turn)
            web.loadUrl("https://www.youtube.com/signin?action_handle_signin=true&next=https%3A%2F%2Fmusic.youtube.com%2F");
        }
    }

    final Runnable poll = new Runnable() {
        public void run() {
            check();
            if (!sent && !isFinishing()) main.postDelayed(this, 1000);
        }
    };

    @Override
    protected void onResume() {
        super.onResume();
        main.postDelayed(poll, 1000);
    }

    @Override
    protected void onPause() {
        main.removeCallbacks(poll);
        super.onPause();
    }

    /** For hum's log: which page, and the names (never the values) of the cookies there. */
    void tell(String url) {
        try {
            android.net.Uri u = android.net.Uri.parse(url);
            org.json.JSONArray names = new org.json.JSONArray();
            for (String site : new String[]{MUSIC, "https://accounts.google.com"}) {
                String c = CookieManager.getInstance().getCookie(site);
                if (c != null) for (String kv : c.split(";")) names.put(site.contains("google") ? "g:" + kv.split("=")[0].trim() : kv.split("=")[0].trim());
            }
            Intent i = new Intent(this, HumService.class).setAction("login-debug");
            i.putExtra("msg", new org.json.JSONObject().put("cmd", "login-debug").put("page", u.getHost() + u.getPath()).put("names", names).toString());
            startForegroundService(i);
        } catch (Exception ignored) {
        }
    }

    /** YouTube Music's cookies, if they are a signed-in session's. */
    static String cookies() {
        CookieManager m = CookieManager.getInstance();
        m.flush();
        String c = m.getCookie(MUSIC);
        return c != null && c.contains("__Secure-3PAPISID=") ? c : null;
    }

    /** To the daemon, through the service (which only talks to the paired hum). */
    static void give(Context ctx, String cookie, boolean renew) {
        Intent i = new Intent(ctx, HumService.class).setAction("account");
        i.putExtra("cookie", cookie).putExtra("renew", renew);
        ctx.startForegroundService(i);
    }

    @Override
    public void onBackPressed() {
        if (web != null && web.canGoBack()) web.goBack();
        else super.onBackPressed();
    }

    @Override
    protected void onDestroy() {
        if (web != null) web.destroy();
        super.onDestroy();
    }
}
