# Exchange Mail for Mac · 1.0 Beta 3

A menu bar app for Apple silicon Macs running macOS 14 or later. It bundles the CLI, MCP server, Hx provider and Python runtime. Outlook, a proxy, Homebrew and a separate Python install are unnecessary for users.

## Try the beta

[Download Beta 3 for Apple silicon](https://github.com/d0lb33/exchange-mail-mcp/releases/tag/v1.0.0b3). Choose the DMG for a first installation. The ZIP is for the in-app updater.

1. Open `ExchangeMail-1.0.0b3-arm64.dmg` and drag **Exchange Mail Beta** to Applications. Use your own Applications folder if you cannot write to the system one. Eject the disk image.
2. Open that copy. The app is ad hoc signed for local testing. It has no Apple Developer ID signature or notarization. macOS may block a downloaded copy. Verify the source and checksum before deciding whether to allow it in Privacy & Security.
3. Use a profile already on the Mac or choose a new name such as `work` and enter your authorized Microsoft public application ID. Device sign-in is the default. Follow Microsoft's prompt, using only the code shown by the app. Do not share the code in chat.
4. Choose what to share. A new named profile stays private until you grant access. **Read mail** allows inspection. **Read and draft** adds drafts and replies. **Manage mail** includes moves, deletions, flags and categories. Saving attachments to disk and requesting sends have their own controls. Enable notifications if you want banners for send requests.
5. Set a signature with optional embedded PNG. You can apply one signature to both message types or configure New mail and Replies independently. The preview blocks hosted images.
6. Choose on-demand or background sync. Select Inbox plus folders to add paths such as Archive. All available history can take considerable time and space. Downloads run through the existing sync worker. Visit **Sync & storage** for progress, errors and approximate payload size. Pausing leaves your cache in place. Sync Inbox now refreshes the recent Inbox window.
7. Select Codex, Claude Code or Claude Desktop to add the user-wide `outlook-beta` MCP server. Restart selected hosts once and ask them to list accounts with `outlook-beta`. You can skip registration and use the menu bar alone.
8. Choose whether to open at login and automatically install new betas. Both switches start off. Look for the envelope in the menu bar. Closing the window leaves the app running.

Click the menu bar envelope to check sync, switch accounts or review a send request. Click **Unread in Inbox** or **Drafts** to open that list in the local cache. **Browse cached mail** resets the filters. The envelope briefly moves when a new approval arrives.

Move the pointer to tilt the envelope in setup or steer the paper plane in the menu. The circular pause button in either view pauses animation in both for this session. Both follow macOS Reduce Motion. To revisit onboarding, choose **General & updates → Run setup again**.

## What changes on an existing installation

Installing the app does not upgrade Homebrew, overwrite the stable `outlook` registration or migrate running chats. Beta sessions use their own shared worker. Existing `outlook` and pinned sessions keep their existing confirmation paths. Disable duplicate connections in the host if you want only the beta review window.

**Settings are shared.** The app uses the CLI's Keychain-backed profiles, encrypted SQLite cache, managed permissions, signature settings and one sync job per account. Saving access changes affects other managed clients, including stable. Pinned servers retain their independent access. Applying sync settings points that account's login job at the app. Use **Keep current settings and continue** to leave the existing job alone. Stop sharing revokes managed access and keeps local sign-in, sync and cached mail.

For a clean evaluation with a fresh profile, run the app executable with a dedicated absolute `EXCHANGE_MAIL_STATE_DIR`. The GUI's preferences and agent configuration files are still per Mac user. Do not register hosts from a temporary location.

## Mail and send review

- Browse folders, filter unread messages, or press Command-F to search cached messages using the [local search syntax](../README.md#live-outlook-search-and-sync). Search is scoped to one profile and the selected folder, in pages of 50. Counts refer to the cache. Missing bodies and folders can make local results incomplete.
- Opening a cached message leaves read state alone. **Fetch message** and **Load formatted copy** explicitly contact Exchange. The cache stores text. The formatted view uses freshly read HTML in memory. Click an attachment to preview supported images, PDFs or text, or save a copy. The app fetches uncached files on request and limits previews and exports to 32 MiB per file. The CLI can handle larger downloads.
- A beta send request opens a time-limited item in **Approvals**. A notification or the envelope badge leads to the saved draft. Review the sender, recipients, Bcc, links, attachments and body. Client names are supplied by the requesting host. They are labels, not proof of identity.
- The formatted preview uses WebKit with scripts and network loads blocked. It reconstructs supported email HTML and inline styles. Small embedded images can render. Remote images, unsupported CSS and differences in Outlook renderers can change the appearance. Check the Text view and link list as well.
- **Reject** retains the draft. **Edit draft** declines the request first and lets you save a plain-text replacement for the authored section. For rich edits, ask the agent to revise the draft or use Outlook. Any edit requires a new review. **Send once** asks for explicit confirmation, reopens the selected profile, checks permissions, compares the saved draft and attempts submission once. Check the requesting host for the result. Never retry a send with an uncertain outcome.
- Closing the app, a dropped review connection or the 115-second deadline declines an outstanding prompt. The app must be running to approve. Deletion still uses the existing separate confirmation flow.

## Updates and removal

**General & updates** checks for 1.0 betas. After opt-in the app checks daily while running and idle. It verifies the signed manifest, SHA-256, channel, version, bundled public key and app health before replacement. The app reopens after an update. The shared worker and app-managed sync job watch the launcher for upgrades. Host caching can still require a reconnect. A new beta must be published to the dedicated channel before it can be downloaded.

To remove the app, first switch app-managed background sync to On demand or reapply it with the stable CLI. Turn off Open at login. Remove only the `outlook-beta` entry in each host you configured. Quit the app and move it to Trash. This keeps the CLI's shared profiles, permissions and cached mail.

## Development

See [beta packaging and updates](../RELEASING.md#desktop-beta). Native views in `Sources/` use a local subprocess bridge in `exchange_mail/desktop.py`. The app requests only the data needed for the current view. The worker uses a separate in-memory review channel in `exchange_mail/desktop_review.py`. The CLI and shared client still own mailbox behavior.

To inspect the UI with synthetic data, build with the DEBUG flag. The release executable excludes the fixture screens.

```sh
mkdir -p dist/beta/screens
swiftc -swift-version 5 -D DEBUG -target arm64-apple-macosx14.0 -parse-as-library \
  native/Sources/*.swift -o dist/beta/Debug
dist/beta/Debug --snapshot "$PWD/dist/beta/screens"
```

Use `--dark` for dark mode and `--compact --still` for a static 970 × 650 window. To record the six steps at 30 fps with simulated cursor movement, run the following with ffmpeg installed.

```sh
mkdir -p dist/beta/motion
dist/beta/Debug --snapshot --motion --dark "$PWD/dist/beta/motion"
ffmpeg -framerate 30 -i dist/beta/motion/frame-%04d.jpg -c:v libx264 -pix_fmt yuv420p -crf 16 -movflags +faststart dist/beta/Setup.mp4
```

For the eight-second menu bar preview, replace `--motion` with `--tray`, use a separate empty frame directory and change the output filename to `Menu-Bar.mp4`.
