# Changelog

## 1.1.1 · 2026-12-17

Requests from AI apps that need your approval now open in Baton's **Approvals** window instead of a Mac dialog. To update, open **General & updates → Check for updates**.

- Review sends, moves to Deleted Items or Trash, category deletions, writing-style changes and Sent-mail sharing in one place. Several waiting requests appear as tabs.
- Edit a draft in **Approvals** before sending. Baton saves your edit, shows the saved version for review again and tells the agent what you changed.
- Edit a proposed writing style before saving it. The agent is told when you change it.
- Drafts you send from Baton use the same review.
- **Settings** now replaces the folder list in the sidebar. **Mail** takes you back. Use Command-1 for mail, Command-2 for Approvals and Command-comma for Settings.
- The message list shows sender avatars, short dates and a clear unread marker. Agent access and sync choices are easier to compare.
- AI apps that were already running before you updated can keep using the old dialog. Quit and reopen them, and start new chats, to use Approvals.

## 1.1.0 · 2026-12-17

**Baton 1.1** brings Outlook, Gmail and Yahoo Mail together in the Mac menu bar, CLI and MCP server.

Already using Exchange Mail? Stay on **Stable**. Open **General & updates → Check for updates → Update and reopen**. Existing accounts, sync settings, agent permissions and connections carry over. Homebrew users keep the same package names.

- Connect Gmail or Yahoo (including Ymail) with an app password. Each new mailbox starts private. Choose which accounts your agents can access and review each outgoing message before sending.
- Search Gmail with its own operators, follow conversations, manage labels and archive messages. Sync mail in the background, read cached messages offline and save rich drafts and threaded replies with attachments and signatures.
- Set up Microsoft 365 with the Outlook client ID and device sign-in by default. Use **Advanced settings** to enter your own authorized client ID. Existing profiles keep their settings.
- Give each account an encrypted **Writing Style** guide. Import, edit, pause or clear it. Agents receive a summary and can request the full enabled guide.
- **Learn my writing style** lets a connected agent propose a guide from selected Sent mail. Redaction can miss sensitive details. Review what you share and approve the guide separately.
- Use `baton` and `baton-mcp` for new command-line connections. Existing launchers continue to work.

## 1.1.0b1 · 2026-12-17

**Baton 1.1 Beta 1** adds Gmail and Yahoo alongside Outlook in the three-pane Mac app, CLI and MCP server. To update from Exchange Mail, open **General & updates**, select **Beta** and click **Check for updates**. New mailboxes start private.

- Exchange Mail becomes Baton. Existing app paths, update channels, Microsoft profiles and MCP registrations carry forward.
- Connect Gmail with an app password. Search with Gmail operators, open live conversations and keep the same email reference across labels.
- Create and rename Gmail labels, assign them individually or in bulk, and archive messages without dropping custom labels.
- Connect Yahoo or Ymail privately. Choose per-account agent permissions, file downloads and individually reviewed SMTP sends.
- Save and edit rich drafts, threaded replies and reply-all messages with attachments and signatures. Recheck recipients and draft revision before sending.
- Search across folders or offline. Read by profile-bound reference, download files and manage read state, stars, supported keywords, folders and moves to Trash.
- Listen with IMAP IDLE, check for missed changes, and resume encrypted mailbox history downloads. Background sync is opt-in.

## 1.0.3 · 2026-12-17

- Browse Inbox, Drafts, Sent Items and Flagged from a new sidebar. Find folders by name or path. The message list and reader fill the window.
- Compose, reply, reply all and edit drafts. Review recipients, links, attachments and text before confirming a single send.
- Open a message to load its formatted copy automatically. Remote images stay blocked until you opt in for that message.
- See categories and flags, change labels, flag messages and mark them read or unread. Older cached messages may need a refresh to show flags.

## 1.0.2 · 2026-12-17

Fixes a recurring setup warning when the Mac app loads sync status or saved
signatures. Accents, emoji and other Unicode text now work in the bundled
helper, including when it checks existing Claude Code settings.

If you saw the warning after upgrading from the Homebrew CLI, update and
reopen Exchange Mail. Keep your current account and review your existing
settings before making changes. No new sign-in is needed for this fix.

## 1.0.1 · 2026-12-17

Exchange Mail can now find its GitHub releases after a repository rename.
The Mac app checks the signed Stable and Beta feeds at the current location.
The CLI and MCP server use the same lookup for update notices.

No sign-in, account migration or configuration changes are needed. In the Mac
app, open **General & updates** and choose **Check for updates**. For the
standalone CLI, run `brew update && brew upgrade d0lb33/mail/exchange-mail`.

## 1.0.0 · 2026-12-17

Exchange Mail for Mac is now available as a signed and notarized menu bar app.
Browse cached mail, manage background sync, configure agent access and
signatures, and review outgoing messages before they send.

- On Apple silicon with macOS 14 or later, download the arm64 ZIP, unzip it
  and move Exchange Mail to Applications. Or run `brew install --cask d0lb33/mail/exchange-mail-app`.
- Already using the CLI? Keep it installed. Open the app and review **Upgrade
  from Homebrew** to reuse your connections, cached mail and sync settings.
- **General & updates** defaults to Stable. Choose Beta for previews and
  decide separately whether to install updates automatically.
- The standalone CLI and MCP server remain available with
  `brew update && brew upgrade d0lb33/mail/exchange-mail`.

## 1.0 Beta 6 · 2026-12-17 · public prerelease

- GitHub Actions now builds, signs and notarizes the Mac app. Homebrew and
  the signed in-app update feed use the same verified ZIP.
- This release focuses on distribution. Mail features, profiles and permissions
  are unchanged from Beta 5.

## 1.0 Beta 5 · 2026-12-17 · public prerelease

- Keychain identifies the signed app and its bundled tools as **Exchange Mail Beta**.
  Existing users may see a new prompt for their login or cache key.
- The new native helper runs only bundled mail entry points and verifies the
  signed app before loading its embedded runtime. Existing profiles, permissions
  and email data carry over without conversion.

## 1.0 Beta 4 · 2026-12-17 · public prerelease

- Install the Developer ID signed and notarized app through the separate
  `d0lb33/mail/exchange-mail-beta` cask or the disk image.
- Upgrade from a Homebrew CLI setup in one screen. Choose existing managed
  connections and running sync jobs, keep permissions and cached mail,
  and choose whether to install future beta updates automatically.
- Check selected files for changes and attempt to restore prior settings
  if a migration fails. Leave custom entries and stopped jobs untouched.

## 1.0 Beta 3 · 2026-12-17 · public prerelease

- Click the menu bar counts to open unread Inbox mail or drafts in the cache.
  Browse and search shortcuts open all cached folders.
- The menu now has a pointer-responsive paper plane, animated counts and sync
  activity. The envelope moves briefly for new approval requests. Setup and
  the menu share a motion toggle and respect macOS Reduce Motion.

## 1.0 Beta 2 · 2026-12-17 · local preview

- Setup now responds to pointer movement with layered parallax, a floating
  envelope and an orbiting paper plane. Each step has its own illustration,
  animated progress marker and staggered entrance.
- Pause the animation from the sidebar or use macOS Reduce Motion. The
  illustration stops updating when the window is inactive.

## 1.0 Beta 1 · 2026-12-17 · local preview

- New Apple silicon menu bar app with guided sign-in, account access, signature
  previews, background sync settings and optional MCP registration.
- Browse and search cached mail, open messages without marking them read,
  fetch formatted copies and preview or save attachments.
- Review a saved draft with rich text and embedded images. Approve once, decline
  or edit. The worker rechecks the mailbox and draft after approval, and other
  chats can keep working during review.
- Optional verified 1.0 beta updates. The stable Homebrew channel stays separate.

## 0.8.0 · 2026-12-16

Upgrade with `brew update && brew upgrade d0lb33/mail/exchange-mail`.
Existing 0.6.x and 0.7.x connections pick up the shared service update automatically.

- Create and edit rich HTML drafts and threaded replies with `--html` or
  `body_format="html"`. Style text, highlights, fonts, buttons and tables.
  HTML is validated before saving and checked on readback. Saved revision
  sends keep the existing user confirmation and link review.
- Search with one Outlook expression. Check words, quoted phrases, Boolean
  groups and field filters against available message data. Use `--deep` or
  `deep=true` for more verification and matching excerpts. Structured and
  inline date filters share local calendar boundaries.
- **Changed defaults.** CLI Outlook search now uses automatic cache and
  server search. Search JSON and MCP collection results default to compact.
  Request `detail=full` for portable IDs or select search `fields`. MCP
  searches default to 20 results even with date filters. Use
  `include_replies=true` to add Inbox reply context on searches.
- Distinguish additional pages from missing data. Report duplicates,
  skipped hits, unverified candidates, cache-only results and mirror
  progress separately. Recognize signed mail and common meeting notices.
- Resolve cached folder paths and omit unknown category lists in search.
  Confirmed empty category lists remain `[]`.

## 0.7.0 · 2026-12-16

Upgrade with `brew update && brew upgrade d0lb33/mail/exchange-mail`.
Existing 0.6.x connections pick up the shared service update automatically.

- **Email signatures by Logan Kent.** Set separate encrypted signatures for
  new mail and replies per account.
  CLI and MCP can apply, switch or omit a signature on individual drafts.
  Agents can manage defaults and reuse embedded PNGs. Send review includes
  verified signature links and identifies the optional logo.
- Send saved and edited Outlook drafts by revision with explicit confirmation.
  Review Reply All, Cc, Bcc, quoted links, inline images and attachments without
  copying the original message into a tool call.
- For existing drafts, read the draft live and pass its `draft_revision` as
  `expected_revision` to `send_draft`. Sending still requires mailbox send
  permission and a separate approval for each message.

## 0.6.2 · 2026-12-16

- Upgrade with `brew update && brew upgrade d0lb33/mail/exchange-mail`.
  Running automatic sync jobs now follow Homebrew upgrades independently
  of MCP, even when no push notifications arrive.
- Keep the same mailbox, sync settings and saved history progress. Stopped
  jobs and on-demand profiles stay idle.
- For the first upgrade from 0.6.0 or 0.6.1, the updated MCP service
  reloads matching older jobs at startup. If MCP was off, start it or run
  `exchange-mail daemon restart` once for the saved job. Use
  `exchange-mail doctor` to check versions.

## 0.6.1 · 2026-12-16

- Reconnect the read-only watcher after a mismatched Hx reply. Validate a
  fresh window against the last checkpoint. Unexpected failures now let
  macOS restart the automatic worker.
- Resume historical downloads while recent mail is still arriving. Preserve
  the saved date range, folder selection and attachment choices.
- See per-profile sync health in `exchange-mail doctor` and `daemon status`.
  MCP warns agents when cached results may be stale.
- Upgrade with `brew update && brew upgrade d0lb33/mail/exchange-mail`.
  If automatic sync is enabled, run `exchange-mail daemon restart` to load
  the fix, then `exchange-mail daemon status`. For named mailboxes, use
  `exchange-mail --account NAME daemon restart` for each configured job.

## 0.6.0 · 2026-12-16

- **Breaking change** — MCP requires the shared local service. The standard
  command launches a lightweight stdio relay. Homebrew starts the worker
  automatically through launchd. Standalone MCP execution has been removed.
- Upgrade with `brew update && brew upgrade d0lb33/mail/exchange-mail`.
  Reconnect pre-0.6 clients once. Keep standard registrations and logins.
  Subsequent compatible upgrades drain active calls, reconnect open relays
  and notify hosts to refresh tools. Hosts that cache schemas or instructions
  may still need a reconnect.
- Use `exchange-mail doctor` or `exchange-mail service status` to compare
  installed and serving versions. Use `service start`, `stop` or `restart`
  to control the worker independently of mail sync.
- Serialize mailbox work across clients, isolate confirmations per session,
  and reuse HTTPS connections for reads within a profile and login. If an
  in-flight call loses its reply, verify its outcome before any retry.

## 0.5.1 · 2026-12-16

- Show Outlook display names for To, Cc, Bcc and Reply-To on full reads.
  MCP exposes `recipient_names` by role and address alongside the existing
  address lists. Reply previews show names only for the selected audience.
- Tell agents never to guess a name from an email address. Use the address
  or a neutral greeting when a name is missing or ambiguous.
- Upgrade with `brew update && brew upgrade d0lb33/mail/exchange-mail`.
  Reconnect Outlook MCP or restart the app to load the updated instructions.

## 0.5.0 · 2026-12-16

- Format drafts, replies and edits with CLI `--markdown` or MCP
  `body_format="markdown"`. Agents are guided to prefer formatted replies.
  Plain text remains the default for existing calls.
- Use `draft_revision` as `expected_revision` to check for changes without
  copying the entire prior body. Use `preserve_quote=true` or
  `--preserve-quote` to replace only the authored reply.
- Preserve nonbreaking spaces in quoted signatures when a host copies them
  as ordinary spaces. Verify saved formatting after Exchange normalizes HTML.
- Upgrade with `brew update && brew upgrade d0lb33/mail/exchange-mail`.
  Reconnect the server or reopen the app to load the new tool schemas.

## 0.4.0 · 2026-12-16

- Return assigned category names on message reads and listings. Verify
  individual and bulk label edits in the original call. Search the cache
  with `category:"Name"` or request missing labels with `--include-categories`
  and MCP `include_categories`.
- List live Outlook categories with `categories` or MCP `list_categories`.
  With write access, use `create-category` or `create_category` to create
  a label with any of 25 Outlook color presets. Blue is preset 7 and
  dark blue is preset 22. Existing categories keep their colors.
- Preview and confirm deletion of one master category with `delete-category`
  or MCP `delete_category`. Verify the remaining list after one write.
  Previously labeled messages can keep the name.
- Agents that check category edits should use `updated` or `unchanged`
  and `readback_verified` in place of the previous `acknowledged` outcome.
- Upgrade with `brew update && brew upgrade d0lb33/mail/exchange-mail`.
  Reconnect your MCP clients or reopen their apps. Existing mailbox
  permissions and sign-ins carry over.

## 0.3.0 · 2026-12-15

- Reuse initialized connections within reads and fetch up to two message
  bodies concurrently. Keep verified bodies through search preview changes.
- Reuse short recent listings and follow up to five Exchange search pages.
  Structured date filters use local calendar days. Use `--time-zone UTC`
  or MCP `time_zone` to choose a different zone.
- New extended sync setups suggest Archive. Existing folder selections and
  search scopes stay unchanged. Use `exchange-mail sync-settings` to edit.
- Upgrade with `brew update && brew upgrade d0lb33/mail/exchange-mail`.
  Quit and reopen connected apps. No new login is required.

## 0.2.4 · 2026-12-15

- After an upgrade, the first update check refreshes GitHub release data.
  The CLI and MCP share that result for the next 24 hours.
- `list_accounts` and `check-update` now report `ahead` when the installed
  version is newer than the published release. `current` means they match.
- Upgrade with `brew update && brew upgrade d0lb33/mail/exchange-mail`.
  Quit and reopen connected apps. No sign-in or setup changes are required.

## 0.2.3 · 2026-12-15

- The CLI now shows ↩ for messages Outlook marks as replied to. MCP and
  JSON expose the same `is_replied` flag when available.
- Inbox summaries can include verified reply text, including older replies
  found with a targeted Sent Items search. Matching subjects alone never
  establish a reply. Use `include_replies=false` for the indicator alone.
- Upgrade with `brew update && brew upgrade d0lb33/mail/exchange-mail`.
  Quit and reopen connected apps. No setup changes are required.

## 0.2.2 · 2026-12-15

- Inbox lists and searches in MCP now include your Sent Items replies.
  Agents can read the sent messages and distinguish direct replies from
  later sends in the same conversation. Missing matches remain unknown.
- Automatic checks use a recent Sent Items window plus cached history.
  Use `include_replies=false` to skip the lookup.
- Upgrade with `brew update && brew upgrade d0lb33/mail/exchange-mail`.
  Quit and reopen connected apps. No setup or sync changes are required.

## 0.2.1 · 2026-12-15

- See connection status, sync settings, recent body counts by folder,
  history progress, last check and errors in `exchange-mail daemon status`
  and the MCP tool `sync_status`.
- Keep existing JSON fields and add `display` and `folders` for agents and scripts.
- Upgrade with `brew update && brew upgrade d0lb33/mail/exchange-mail`.
  Quit and reopen connected MCP apps. No new setup is required.

## 0.2.0 · 2026-12-15

- Choose on-demand, background Inbox or extended folder sync for each
  mailbox. Configure history and optional encrypted attachment caching in
  setup or with `exchange-mail sync-settings`.
- Use `manage_sync`, `sync_status` and `sync_now` in an MCP app. Only the
  user can enable automatic startup in Terminal.
- MCP reads use recent cache entries when possible. Explicit live reads
  and server searches remain available. Send approval is unchanged.
- Upgrade with `brew update && brew upgrade d0lb33/mail/exchange-mail`.
  Restart connected apps. Existing accounts stay on demand until enabled.
  Before uninstalling, choose on demand to remove automatic login jobs.

## 0.1.0 · Homebrew revision 1 · 2026-12-15

- Change access, confirmed sending and downloads independently for each
  mailbox with `exchange-mail permissions` or the `manage_permissions` MCP tool.
- Review and approve changes in Terminal. Existing connections pick up
  the new permissions on the next request.
- For a fresh installation, run `exchange-mail setup`. If replacing an early
  registration with app access flags, remove its Outlook MCP entry and run
  `exchange-mail setup --agents-only`. Restart those apps after registration.
- Homebrew reports `0.1.0_1`. The application stays at `0.1.0`, so use
  `brew update && brew upgrade d0lb33/mail/exchange-mail` to get this revision.

## 0.1.0 · 2026-12-15

First public release of the MCP server for Apple Silicon Macs.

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
