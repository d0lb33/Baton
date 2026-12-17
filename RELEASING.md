# Releasing Exchange Mail

The source and tagged release archives live in
[d0lb33/exchange-mail-mcp](https://github.com/d0lb33/exchange-mail-mcp).
The [d0lb33/mail tap](https://github.com/d0lb33/homebrew-mail)
contains the stable formula and desktop beta cask. Homebrew uses
Python 3.13 and pinned dependency wheels on Apple Silicon with macOS Sonoma or newer.

## GitHub Actions releases

Push reviewed source directly to GitHub. Every branch push to `main` or
`desktop-beta-1.0` and pull request targeting either branch runs offline
tests. A version tag alone never deploys. Only a manual **publish** request
on the [Release workflow](https://github.com/d0lb33/exchange-mail-mcp/actions/workflows/release.yml)
can distribute a build. The workflow definition runs from `main`.

| Source branch | Tag | Result |
| --- | --- | --- |
| `main` | `vX.Y.Z` | Stable CLI, GitHub Latest and the Homebrew formula |
| `desktop-beta-1.0` | `v1.0.0bN` | Notarized Mac beta, GitHub prerelease, cask and signed update feed |

Use the version bump script on the corresponding branch. Put the public
release notes first in CHANGELOG.md. Review the diff, scan it for secrets,
run the tests and push the release commit. Wait for **Checks** to pass.
Create an annotated tag on that commit and push it. For example, on the
beta branch with the next unused version prepared and committed.

```sh
git tag -a v1.0.0b7 -m "Exchange Mail Beta 7"
git push origin refs/tags/v1.0.0b7
./scripts/release check v1.0.0b7
```

Review the build on GitHub. This next command approves publication of
that exact release. It starts a new run which repeats verification.

```sh
./scripts/release publish v1.0.0b7
```

Use the same commands with a stable tag for a CLI release. The helper
requires Python 3 and an authenticated GitHub CLI with workflow access.
Alternatively select **Run workflow** on **main**, supply the tag and
the full commit SHA from `git rev-parse 'v1.0.0b7^{commit}'`, and choose
**check** or **publish**. Check mode accepts existing tags on the channel.
Publication requires the current branch tip. Never reuse a released version.
If a job stops after an upload, compare the published hashes, tap and feed
before taking further action. Do not blindly retry a partially published build.

### Verify beta signing without publishing

Run `gh workflow run verify-signing.yml --ref main -R d0lb33/exchange-mail-mcp`
after rotating credentials. This manual workflow uses the release signing
script on the pinned Beta 5 app source. A build-only patch lets the Python
builder use an isolated installation prefix while preserving the Mac runner’s
Keychain home. The test submits the signed disk image to
Apple, validates the stapled app and disk image, then checks the packaged ZIP
and MCP server on the disposable Mac. It has read-only repository access,
uses no tap token and uploads no release assets. Update the pinned commit,
archive name and expected CLI version together when changing the test fixture.

### One-time GitHub configuration

Restrict the [GitHub environments](https://github.com/d0lb33/exchange-mail-mcp/settings/environments)
`stable` and `beta` to deployments from `main`. Set `TAP_TOKEN` in both.
Use a fine-grained token limited to Contents read/write on
`d0lb33/homebrew-mail`. The workflow uses GitHub's built-in job token for
the source repository. Only the beta environment needs the following secrets.

| Secret | Value |
| --- | --- |
| `DEVELOPER_ID_P12_B64` | Base64 of a password-protected Developer ID Application certificate exported with its private key |
| `P12_PASSWORD` | Password for that export |
| `APPLE_ID` | Apple Account email for notarization |
| `NOTARY_PASSWORD` | Dedicated Apple app-specific password |
| `BETA_PUBLISHER_B64` | Base64 of the original 32-byte Ed25519 update key. A new key breaks installed clients. |

From the original signing Mac, use these commands when ready to configure
the hosted signer. Keep the encrypted export outside the checkout and adjust
its path below. Back up both keys securely and never print or commit them.

```sh
set -o pipefail
repo=d0lb33/exchange-mail-mcp
base64 < "$HOME/DeveloperID.p12" | tr -d '\n' | gh secret set DEVELOPER_ID_P12_B64 -R "$repo" --env beta
base64 < dist/.beta-signing/publisher.ed25519 | tr -d '\n' | gh secret set BETA_PUBLISHER_B64 -R "$repo" --env beta
for name in P12_PASSWORD APPLE_ID NOTARY_PASSWORD; do
  gh secret set "$name" -R "$repo" --env beta
done
for channel in stable beta; do
  gh secret set TAP_TOKEN -R "$repo" --env "$channel"
done
```

### Local fallback

The following local procedures are for testing and recovery. Use one
publishing path per version. Leave the stable formula unchanged for a beta.

## Local desktop beta

The Mac app uses an independent channel. Never replace the stable
formula with a beta or mark a beta as GitHub Latest. The formula builder refuses prereleases.
Use an Apple silicon Mac, Xcode, uv and a clean reviewed checkout. To prepare
a later beta, run `.venv/bin/python scripts/bump_version.py 1.0.0b7` with the
next unused number, then sync the locked environment.

```sh
uv sync --all-packages --locked
EXCHANGE_MAIL_TEST_LAUNCHD=1 .venv/bin/python -m unittest discover -s tests -q
.venv/bin/python -m scripts.check_hx_map
.venv/bin/python -m scripts.notarize_beta --identity "$DEVELOPER_ID_SHA1" --notes "Short release notes"
.venv/bin/python -m scripts.test_beta
git diff --check
```

The builder uses a relocatable uv-managed CPython 3.13.12 and hash-locked
dependencies. It generates the app, DMG, update ZIP and signed manifest in
`dist/beta`. The test installs that ZIP over a disposable placeholder, checks
the private review channel and a fresh MCP catalog with no real account.
Use `security find-identity -v -p codesigning` to select the authorized
Developer ID Application SHA-1 identity. Store notarization credentials
interactively with `xcrun notarytool store-credentials exchange-mail-beta`.
Do not put secrets in the environment, source tree or shell arguments.

The release build signs the embedded runtime and app with hardened runtime
and secure timestamps, then signs and submits the DMG to Apple. It staples
and assesses both tickets before creating the ZIP and signed feed. If the
wait times out, rerun with `--resume` in place of `--identity …` to wait
for the saved submission under `dist/beta/notary-<version>`. Inspect any
rejection with `xcrun notarytool log ID --keychain-profile exchange-mail-beta`.
Use `scripts.build_beta` only for ad hoc local tests before a release build.

**Keep the publisher key private.** The first build creates a mode-0600 Ed25519
key at `dist/.beta-signing/publisher.ed25519`. Back it up securely before
cleaning dist or distributing builds. Restore the same key on future builders.
Only the public key goes in the app. A different key requires a manual reinstall.
Do not upload the dist directory, credentials, fixture directories or key.

For an explicitly authorized release, upload only the versioned DMG and ZIP
to the GitHub **prerelease** tag `v1.0.0bN` on `d0lb33/exchange-mail-mcp`.
Download the ZIP again and compare its SHA-256 to the manifest. Then publish
only `manifest.json` on the separate, persistent `desktop-beta` prerelease.
This last asset activates the update for opted-in users. Keep both releases
out of Latest. Never replace an already released ZIP. To fix a bad release,
increment the beta number and publish a corrected build. The updater rejects
downgrades and changes to the expected version during an install.

After verifying the public download, update `Casks/exchange-mail-beta.rb`
in the tap. Match `version "1.0.0,N"` to the bundle's short and build versions
and pin the SHA-256 of the final ZIP containing the stapled app. The disk
image is stapled after packaging, so the enclosed app lacks its own
offline ticket. Use the ZIP for the cask. Verify `xcrun stapler validate`
and `syspolicy_check distribution` on the installed app. Test first launch
through Launch Services with quarantine intact. Retain `auto_updates true`.
Verify `brew style --cask`, `brew audit --cask` and `brew livecheck --cask`
for the cask and test a fresh install and upgrade in isolation.
Leave `Formula/exchange-mail.rb` untouched during a beta release.

## Prepare a release

1. Start from a clean, reviewed checkout. Use a patch for compatible fixes,
   a minor version for features and a major version for breaking changes
   after 1.0. Before 1.0, bump the minor version for breaking changes.
   Document any migration in the changelog. Never reuse a published tag.
2. Run `uv sync --all-packages --locked`, then
   `.venv/bin/python scripts/bump_version.py 0.1.1` with the next version.
   This updates the runtime, both manifests, the provider pin and lockfile.
3. Review the diff and run these checks. The tests use synthetic data.

   ```sh
   uv sync --all-packages --locked
   .venv/bin/python -m unittest discover -s tests -q
   .venv/bin/python -m scripts.check_hx_map
   ./mail --version
   ./mail-mcp --version
   git diff --check
   ```

   On a logged-in test Mac, also exercise the temporary LaunchAgent with
   `EXCHANGE_MAIL_TEST_LAUNCHD=1 .venv/bin/python -m unittest discover -s tests -p test_shared_service.py -q`.
   Two SDK clients should survive a launcher change and restart, receive
   catalog notifications and keep separate synthetic prompts. The test
   cleans up its job. It uses a disposable state directory.
   Also run `EXCHANGE_MAIL_TEST_LAUNCHD=1 .venv/bin/python -m unittest discover -s tests -p test_sync_upgrade.py -q`
   to check the legacy handoff and an independent worker upgrade with a
   quiet synthetic push stream and a saved history checkpoint.

4. Commit the reviewed release and build from that exact commit with
   `uv run --python 3.13 scripts/homebrew.py`. The build writes two project
   wheels inside a tar archive and a matching formula in
   `dist/homebrew/<version>/`. Inspect the contents and scan for secrets.
   Keep credentials, mailbox content, captures and machine paths out of both repositories.

## Manual publication and verification

For the example version 0.1.1, push the reviewed commit and tag,
then publish the same archive used to generate the formula.

```sh
version=0.1.1
git tag -a "v$version" -m "Exchange Mail $version"
git push origin main "v$version"
gh release create "v$version" --verify-tag --title "Exchange Mail $version" \
  --notes-file CHANGELOG.md "dist/homebrew/$version/exchange-mail-$version.tar.gz"
```

Verify anonymous download and compare SHA-256 with the formula. Copy the generated
`exchange-mail.rb` to `Formula/exchange-mail.rb` in the tap. Review, commit
and push it promptly. Verify a fresh install and `brew test d0lb33/mail/exchange-mail`.
Check `exchange-mail doctor` and `list_accounts` in the same open chat.
Reconnect once if upgrading from before 0.6. Maintain the relay handshake
and notification framing across compatible upgrades. Existing sessions
retain the relay version they started with. For a regression, release a new patch.
Changing binaries cannot undo mailbox operations.

The daily checker reads GitHub's latest published release. A tag alone
cannot trigger it. Only release tags of the form `vMAJOR.MINOR.PATCH` qualify.
Drafts and prereleases are ignored.

## Homebrew revisions

For a same-version rebuild, use `uv run --python 3.13 scripts/homebrew.py --revision 1`
with the next revision number. Publish the resulting archive under its own
tag, for example `v0.1.0-brew.1`, with `gh release create --latest=false`.
Leave the original version tag and stable release in place. Update the tap
with the generated formula and check `brew list --versions exchange-mail`.
Only Homebrew detects the revision. The daily checker compares app versions.

## Local tap test

From the checkout, run `uv run --python 3.13 scripts/homebrew.py --local`.
It prints the commands to install the generated Git tap from
`dist/homebrew/local-tap`. Keep the checkout mounted. Use a different
Homebrew installation for tests if the public formula is already installed.

Ask a running MCP app to list accounts. Build a newer local version and ask
again. Check for one `update_notice` and a link to the upgrade command in the
response. The local build reads only the local formula's version on each
live tool call. Local and public formulas use different URLs. Never copy
a local formula to the public tap.
