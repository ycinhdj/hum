# shellcheck shell=bash
# CI: put the newest Android build-tools on PATH and point ANDROID_JAR at platform 36 (installing it if needed).
SDK=${ANDROID_HOME:-${ANDROID_SDK_ROOT:?no Android SDK}}
if [ ! -f "$SDK/platforms/android-36/android.jar" ]; then
    yes | "$SDK/cmdline-tools/latest/bin/sdkmanager" "platforms;android-36" >/dev/null
fi
BT=$(find "$SDK/build-tools" -mindepth 1 -maxdepth 1 -type d | sort -V | tail -n1)
export PATH="$BT:$PATH"
export ANDROID_JAR="$SDK/platforms/android-36/android.jar"
echo "build-tools: $BT"
