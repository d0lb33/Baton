# Changelog

## 0.1.0 · 2026-12-15

First public release of Exchange Mail MCP for Apple Silicon Macs.

- Install the CLI and local MCP server from the `d0lb33/mail` Homebrew tap.
- Register one Outlook server with Claude Desktop, Claude Code or Codex.
  Connect accounts, set aliases and review access in Terminal.
- Search and read mail, sync a local cache, download attachments and
  create drafts. Mailbox edits are opt-in. Every send needs confirmation.
- Keep separate login and cache keys in macOS Keychain. Encrypt local
  mailbox databases with SQLCipher.
- Check stable GitHub releases daily and notify the host when an update is available.

The version sequence starts here. Private preview builds used a separate local
tap and higher version numbers. Follow the [switching instructions](README.md#switch-from-a-local-preview)
to move to the public tap.
