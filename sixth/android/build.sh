#!/bin/sh
# Builds dist/checkpost.apk for 64-bit Android phones. --debug makes one that a computer can inspect.
# Needs Go, a JDK, and on Ubuntu or Debian: apt install aapt apksigner zipalign dalvik-exchange libandroid-23-java
# The signing key is dist/signing.keystore, or the file in CHECKPOST_KEYSTORE. Keep it: Android
# only installs an update that was signed with the same key.
set -eu
cd "$(dirname "$0")/.."
SDK=${ANDROID_JAR:-/usr/lib/android-sdk/platforms/android-23/android.jar}
KEY=${CHECKPOST_KEYSTORE:-dist/signing.keystore}
DEBUG=; OUT=dist/checkpost.apk
[ "${1:-}" = --debug ] && DEBUG=--debug-mode && OUT=dist/checkpost-debug.apk
W=dist/android; rm -rf "$W"; mkdir -p "$W/classes" "$W/apk/lib/arm64-v8a"

GOOS=android GOARCH=arm64 CGO_ENABLED=0 go build -trimpath -buildvcs=false -ldflags "-s -w" -o "$W/apk/lib/arm64-v8a/libcheckpost.so" ./cmd/checkpost
LIBS=lib/arm64-v8a/libcheckpost.so
if [ -n "$DEBUG" ]; then # the Android emulator on a PC; Go has no android/amd64 without the NDK
	LIBS="$LIBS lib/x86_64/libcheckpost.so"; mkdir -p "$W/apk/lib/x86_64"
	GOOS=linux GOARCH=amd64 CGO_ENABLED=0 go build -trimpath -buildvcs=false -ldflags "-s -w" -o "$W/apk/lib/x86_64/libcheckpost.so" ./cmd/checkpost
fi
javac -nowarn --release 8 -cp "$SDK" -d "$W/classes" android/java/local/guard/app/*.java
dalvik-exchange --dex --min-sdk-version=26 --output="$W/apk/classes.dex" "$W/classes"
aapt package -f $DEBUG -M android/AndroidManifest.xml -S android/res -I "$SDK" -0 arsc -F "$W/raw.apk"
(cd "$W/apk" && aapt add ../raw.apk classes.dex $LIBS >/dev/null)
zipalign -f 4 "$W/raw.apk" "$W/aligned.apk"
[ -f "$KEY" ] || keytool -genkeypair -keystore "$KEY" -storepass checkpost -alias app -keyalg RSA -keysize 3072 -validity 10000 -dname "CN=Checkpost" 2>/dev/null
apksigner sign --ks "$KEY" --ks-pass pass:checkpost --out "$OUT" "$W/aligned.apk"
apksigner verify --min-sdk-version 26 "$OUT"
echo "$OUT"
