# Releasing Exchange Mail

The source and tagged release archives live in
[d0lb33/exchange-mail-mcp](https://github.com/d0lb33/exchange-mail-mcp).
The [d0lb33/mail tap](https://github.com/d0lb33/homebrew-mail)
contains only the formula, license and installation notes. Homebrew uses
Python 3.13 and pinned dependency wheels on Apple Silicon with macOS Sonoma or newer.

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

## Publish and verify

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
