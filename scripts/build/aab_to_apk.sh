#!/usr/bin/env bash
# Downloads the store .aab at $AAB_URL and leaves app.apk, signed with a throwaway key; exports APP_ID.
set -euo pipefail
curl -sSfL "$AAB_URL" -o app.aab
curl -sSfL https://github.com/google/bundletool/releases/download/1.18.1/bundletool-all-1.18.1.jar -o bundletool.jar
keytool -genkeypair -keystore debug.jks -storepass android -keypass android -alias clip \
  -keyalg RSA -keysize 2048 -validity 30 -dname "CN=clip" >/dev/null 2>&1
java -jar bundletool.jar build-apks --bundle=app.aab --output=app.apks --mode=universal \
  --ks=debug.jks --ks-pass=pass:android --ks-key-alias=clip --key-pass=pass:android
unzip -o -q app.apks universal.apk && mv universal.apk app.apk && rm -f app.aab app.apks
AAPT2=$(ls "$ANDROID_HOME"/build-tools/*/aapt2 | sort -V | tail -1)
echo "APP_ID=$("$AAPT2" dump packagename app.apk | tr -d '\r')" >> "$GITHUB_ENV"
