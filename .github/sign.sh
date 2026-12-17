#!/bin/bash
set -euo pipefail
umask 077
# The user keychain search list is HOME-specific. Configure and query it
# under the same isolated build home used by notarize_beta and its children.
: "${RUNNER_TEMP:?}"
login="$HOME/Library/Keychains/login.keychain-db"
export HOME="$RUNNER_TEMP/mail-build-home"
export UV_PYTHON_INSTALL_DIR="$HOME/.local/share/uv/python"
mkdir -p "$HOME/Library/Keychains"
: "${DEVELOPER_ID_P12_B64:?}" "${P12_PASSWORD:?}" "${APPLE_ID:?}" "${NOTARY_PASSWORD:?}" "${BETA_PUBLISHER_B64:?}"
tmp=$(mktemp -d "$RUNNER_TEMP/mail.XXXXXXXX")
chain="$tmp/signing.keychain-db"
key=dist/.beta-signing/publisher.ed25519
cleanup() {
  security delete-keychain "$chain" >/dev/null 2>&1 || true
  rm -f "$tmp/id.p12" "$key"
}
trap cleanup EXIT
mkdir -p dist/.beta-signing
printf %s "$BETA_PUBLISHER_B64" | base64 -D > "$key"
unset BETA_PUBLISHER_B64
.venv/bin/python - <<'PY'
import hashlib
from scripts.build_beta import keypair
if hashlib.sha256(keypair().public_key().public_bytes_raw()).hexdigest() != '082c56e34230a4c52f006869f8ed572bf65fa2d8228a6d30e6d8385e00629a94':
    raise SystemExit('Incorrect publisher key')
PY
password=$(openssl rand -hex 32)
security create-keychain -p "$password" "$chain"
security set-keychain-settings -lut 3600 "$chain"
security unlock-keychain -p "$password" "$chain"
printf %s "$DEVELOPER_ID_P12_B64" | base64 -D > "$tmp/id.p12"
unset DEVELOPER_ID_P12_B64
security import "$tmp/id.p12" -P "$P12_PASSWORD" -T /usr/bin/codesign -k "$chain"
unset P12_PASSWORD
security set-key-partition-list -S apple-tool:,apple:,codesign: -s -k "$password" "$chain" >/dev/null
security list-keychains -d user -s "$chain" "$login"
security default-keychain -d user -s "$chain"
identity=$(security find-identity -v -p codesigning "$chain" | awk '/"Developer ID Application: / {print $2}')
[[ "$identity" =~ ^[A-F0-9]{40}$ ]]
team=$(security find-identity -v -p codesigning "$chain" | sed -En 's/.*"Developer ID Application: .*\(([A-Z0-9]{10})\)".*/\1/p')
[[ "$team" =~ ^[A-Z0-9]{10}$ ]]
security find-identity -v -p codesigning | grep -F "$identity" >/dev/null
xcrun notarytool store-credentials exchange-mail-beta --apple-id "$APPLE_ID" --team-id "$team" --password "$NOTARY_PASSWORD"
unset NOTARY_PASSWORD APPLE_ID
umask 022
.venv/bin/python -m scripts.notarize_beta --identity "$identity" --notes "Exchange Mail Beta. See the release notes on GitHub."
.venv/bin/python -m scripts.test_beta
