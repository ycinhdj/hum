package com.ycinhdj.hum;

import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.graphics.Bitmap;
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
            public void onPageStarted(WebView v, String url, Bitmap icon) {
                check(url);
            }

            @Override
            public void onPageFinished(WebView v, String url) {
                check(url);
            }

            @Override
            public boolean shouldOverrideUrlLoading(WebView v, WebResourceRequest r) {
                String h = r.getUrl().getHost();       // Google's and YouTube's pages here; anything else, a browser
                if (h != null && (h.endsWith("google.com") || h.endsWith("youtube.com") || h.endsWith("gstatic.com")
                        || h.endsWith("googleusercontent.com") || h.endsWith("youtube-nocookie.com"))) return false;
                try {
                    startActivity(new Intent(Intent.ACTION_VIEW, r.getUrl()));
                } catch (Exception ignored) {
                }
                return true;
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

    /** music.youtube.com, signed in: hand the cookies over (once). */
    void check(String url) {
        if (sent || url == null || !url.startsWith(MUSIC)) return;
        String c = cookies();
        if (c == null) return;
        sent = true;
        give(this, c, false);
        Toast.makeText(this, "hum: signed in, checking with YouTube Music…", Toast.LENGTH_SHORT).show();
        finish();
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
