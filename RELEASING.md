# Releasing Exchange Mail

## GitHub Actions releases

Both channels use **one app** and the same publisher key. A push runs
offline tests. A tag alone never publishes. Only a manual
[Release workflow](https://github.com/d0lb33/exchange-mail-mcp/actions/workflows/release.yml)
dispatch with **publish** on `main` can distribute a build.

| Tag example | Distribution |
| --- | --- |
| `v1.1.0b1` | GitHub prerelease and signed preview feed. Leaves Latest, the cask and CLI formula unchanged. |
| `v1.1.0` | GitHub Latest, signed stable feed, Mac cask and CLI formula. |

The app defaults to **Stable** and only checks the manifest attached to
GitHub Latest. **Beta** checks that feed and the `desktop-preview` prerelease.
The first beta creates this feed. An absent preview feed is fine. The updater
compares numeric versions, orders a final above its previews and never
installs an older build. It verifies the signature, channel, version, download
digest, bundle identifier, publisher key, code signature and self-test.
The same ZIP powers Homebrew and in-app updates.

### Prepare a release

1. Start on a clean, reviewed `main`. Choose a higher version. Run
   `.venv/bin/python scripts/bump_version.py 1.1.0b1` with that version.
   Beta numbers run from 1 to 255. Use the same base version without the
   suffix to graduate a beta to stable. For stable, update the ZIP link
   in README.md. Write public release notes first in CHANGELOG.md.
2. Test locally on a logged-in Mac with Xcode and uv.

   ```sh
   uv sync --all-packages --locked
   EXCHANGE_MAIL_TEST_LAUNCHD=1 .venv/bin/python -m unittest discover -s tests -q
   .venv/bin/python -m scripts.check_hx_map
   .venv/bin/python -m scripts.build_desktop --no-dmg
   .venv/bin/python -m scripts.test_desktop
   ```

   Local builds use a disposable publisher key in ignored storage. Never
   distribute these builds or copy test keys into Actions. For stable, also
   run `uv run --python 3.13.12 scripts/homebrew.py`. Inspect the archive
   and formula under `dist/homebrew/<version>/`.
3. Review the diff, scan it for secrets, commit and push main. Wait for
   Checks to pass. Tag the exact commit. For example, for a preview run

   ```sh
   git tag -a v1.1.0b1 -m "Exchange Mail 1.1 Beta 1"
   git push origin refs/tags/v1.1.0b1
   ./scripts/release check v1.1.0b1
   ```

4. Review the build. To rehearse signing and Apple notarization without
   publishing, run `./scripts/release sign v1.1.0b1`. Once authorized,
   run `./scripts/release publish v1.1.0b1`. Substitute a stable tag for
   the official release. Signing and publishing both verify the source
   again and require the tagged revision to be the current main tip.

### GitHub configuration

Restrict both `beta` and `stable` environments to deployments from `main`.
The shared signing job has read-only repository access and uses the existing
`beta` environment for both channels. It needs these secrets.

| Secret | Value |
| --- | --- |
| `DEVELOPER_ID_P12_B64` | Base64 password-protected Developer ID Application certificate and private key |
| `P12_PASSWORD` | Password for that export |
| `APPLE_ID` | Apple Account email for notarization |
| `NOTARY_PASSWORD` | Dedicated Apple app-specific password |
| `BETA_PUBLISHER_B64` | Base64 original 32-byte Ed25519 update key for both channels |

Keep backups securely outside the checkout. The publisher public key hash
is pinned in the signing and verification scripts. Rotation needs a migration
for installed apps. Never print secrets or commit keys or signing exports.

Only the signed ZIP, disk image and manifest pass to the publication job.
This job uses the built-in GitHub token and the matching channel environment.
Only `stable` needs `TAP_TOKEN`, scoped to Contents read/write on
`d0lb33/homebrew-mail`. Stable generates the formula and the cask together
from the verified downloads. Edit `.github/cask.rb.in` and `.github/tap.md`
in this repository when changing the cask or tap instructions.

### Renaming the GitHub repository

Rename the existing public repository under the same owner. Keep the old
name unused so [GitHub redirects](https://docs.github.com/en/repositories/creating-and-managing-repositories/renaming-a-repository)
continue working for 1.0.0, old Homebrew recipes and the signed updater’s
rate-limit fallback. The 1.0.0 CLI ignores API redirects. Its users can
upgrade directly with Homebrew even if an update notice is unavailable.

- Check `gh api repositories/1497990902 --jq .full_name` before and after.
  The app and CLI verify the repository ID and owner. The release helper
  resolves the same ID, and Actions checks the IDs before generating URLs.
- Update Git remotes, static documentation links and existing Homebrew
  URLs in the tap. The next stable release regenerates both recipes and
  the tap README from the current Actions repository name. Local formula
  builds outside Actions use the original name.
- Test old and new public URLs and the signed update on a disposable
  installation. Keep the versioned ZIP naming convention, bundle layout,
  app identifier and signing key compatible with installed versions.
  A repository rename alone does not migrate an app name or launcher path.

### Verify and recover

Compare public SHA-256 values with the release notes and signed manifest.
Check a quarantined cask installation with `xcrun stapler validate` and
`syspolicy_check distribution`. Check `brew style --cask`, `brew audit --cask`
and `brew livecheck --cask`, and verify both update settings from a disposable
copy. For stable, confirm Latest, the cask and the CLI formula all agree.
For a beta, verify that Stable still points to the prior official release.

After a partial upload, inspect the versioned downloads, feed and tap before
taking action. Never overwrite a published version or retry an uncertain
publication blindly. Repair missing pointers only after matching the original
assets. Publish a higher version to correct a bad build.
