#!/usr/bin/env bash
# Build the hum companion APK without Gradle: aapt2 + javac + d8 + apksigner.
# Runs on the phone (pkg install openjdk-21 aapt2 d8 apksigner) and in CI (Android SDK build-tools on PATH).
#   ANDROID_JAR        platform jar (default: ~/.local/opt/android-sdk/android-36/android.jar)
#   HUM_KEYSTORE       signing keystore (default: ~/.config/hum/companion.keystore, created if missing)
#   HUM_KEYSTORE_PASS  its password (default: read from ~/.config/hum/keystore.pass)
#   HUM_REQUIRE_KEY=1  fail instead of creating a key (CI: releases must use the one release key)
set -euo pipefail
cd "$(dirname "$0")"
JAR=${ANDROID_JAR:-$HOME/.local/opt/android-sdk/android-36/android.jar}
VERSION=$(sed -n 's/^__version__ = "\(.*\)"/\1/p' ../src/hum/__init__.py)
IFS=. read -r MAJ MIN PAT <<<"${VERSION%%[-+]*}"
CODE=$((MAJ * 1000000 + MIN * 1000 + PAT))          # monotonic with the version, so updates install over
OUT=build
rm -rf "$OUT" && mkdir -p "$OUT/gen" "$OUT/classes" "$OUT/dex"

aapt2 compile --dir res -o "$OUT/res.zip"
aapt2 link -o "$OUT/base.apk" -I "$JAR" --manifest AndroidManifest.xml --java "$OUT/gen" \
    --min-sdk-version 26 --target-sdk-version 36 --version-code "$CODE" --version-name "$VERSION" "$OUT/res.zip"
mapfile -t SOURCES < <(find src "$OUT/gen" -name '*.java')
javac -nowarn -Xlint:none -source 17 -target 17 -cp "$JAR" -d "$OUT/classes" "${SOURCES[@]}"
mapfile -t CLASSES < <(find "$OUT/classes" -name '*.class')
d8 --release --min-api 26 --lib "$JAR" --output "$OUT/dex" "${CLASSES[@]}"
cp "$OUT/base.apk" "$OUT/unsigned.apk"
python3 -c 'import sys, zipfile; zipfile.ZipFile(sys.argv[1], "a", zipfile.ZIP_DEFLATED).write(sys.argv[2], "classes.dex")' \
    "$OUT/unsigned.apk" "$OUT/dex/classes.dex"

KS=${HUM_KEYSTORE:-$HOME/.config/hum/companion.keystore}
PASSFILE=$HOME/.config/hum/keystore.pass
if [ ! -f "$KS" ]; then
    [ "${HUM_REQUIRE_KEY:-0}" = 1 ] && { echo "build.sh: no keystore at $KS" >&2; exit 1; }
    mkdir -p "$(dirname "$KS")"
    head -c 24 /dev/urandom | base64 | tr -d '/+=' > "$PASSFILE" && chmod 600 "$PASSFILE"
    keytool -genkeypair -keystore "$KS" -storepass "$(cat "$PASSFILE")" -keypass "$(cat "$PASSFILE")" -alias hum \
        -keyalg RSA -keysize 3072 -validity 10000 -dname "CN=hum companion" >/dev/null 2>&1
fi
PASS=${HUM_KEYSTORE_PASS:-$(cat "$PASSFILE")}
apksigner sign --ks "$KS" --ks-pass "pass:$PASS" --ks-key-alias hum --out "hum-companion.apk" "$OUT/unsigned.apk"
apksigner verify hum-companion.apk
echo "hum-companion.apk $VERSION ($CODE)"
