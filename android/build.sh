#!/data/data/com.termux/files/usr/bin/bash
# Build the hum companion APK on the phone itself: aapt2 + javac + d8 + apksigner, no Gradle.
# Needs: pkg install openjdk-21 aapt2 d8 apksigner, and an android.jar (ANDROID_JAR, default API 36 below).
set -euo pipefail
cd "$(dirname "$0")"
JAR=${ANDROID_JAR:-$HOME/.local/opt/android-sdk/android-36/android.jar}
OUT=build
rm -rf "$OUT" && mkdir -p "$OUT/res" "$OUT/gen" "$OUT/classes" "$OUT/dex"

aapt2 compile --dir res -o "$OUT/res.zip"
aapt2 link -o "$OUT/base.apk" -I "$JAR" --manifest AndroidManifest.xml --java "$OUT/gen" \
    --min-sdk-version 26 --target-sdk-version 36 --version-code 2 --version-name 0.2.0 "$OUT/res.zip"
javac -nowarn -source 17 -target 17 -Xlint:-options -cp "$JAR" -d "$OUT/classes" \
    $(find src "$OUT/gen" -name '*.java')
d8 --release --min-api 26 --lib "$JAR" --output "$OUT/dex" $(find "$OUT/classes" -name '*.class')
cp "$OUT/base.apk" "$OUT/unsigned.apk"
python3 -c "import sys, zipfile; zipfile.ZipFile(sys.argv[1], \"a\", zipfile.ZIP_DEFLATED).write(sys.argv[2], \"classes.dex\")" "$OUT/unsigned.apk" "$OUT/dex/classes.dex"

# a self-signed key made on first build, kept outside the repo; set HUM_KEYSTORE(_PASS) to use your own
KS=${HUM_KEYSTORE:-$HOME/.config/hum/companion.keystore}
PASS=${HUM_KEYSTORE_PASS:-humhum}
if [ ! -f "$KS" ]; then
    mkdir -p "$(dirname "$KS")"
    keytool -genkeypair -keystore "$KS" -storepass "$PASS" -keypass "$PASS" -alias hum -keyalg RSA -keysize 2048 \
        -validity 10000 -dname "CN=hum companion" >/dev/null 2>&1
fi
apksigner sign --ks "$KS" --ks-pass "pass:$PASS" --ks-key-alias hum --out hum-companion.apk "$OUT/unsigned.apk"
apksigner verify hum-companion.apk && ls -la hum-companion.apk
