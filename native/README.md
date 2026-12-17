# Exchange Mail for Mac · 1.0 Beta 6

A menu bar app for Apple silicon Macs running macOS 14 or later. It bundles the CLI, MCP server, Hx provider and Python runtime. Outlook, a proxy, Homebrew and a separate Python install are unnecessary for users.

## Try the beta

Install the signed, notarized app through Homebrew and open it from Applications.

```sh
brew install --cask d0lb33/mail/exchange-mail-beta
open -a "Exchange Mail Beta"
```

If Homebrew requests trust, review the [cask](https://github.com/d0lb33/homebrew-mail/blob/main/Casks/exchange-mail-beta.rb) first. If you already installed a manual copy, use the in-app updater to avoid an Applications folder conflict.

Alternatively, [download Beta 6 for Apple silicon](https://github.com/d0lb33/exchange-mail-mcp/releases/tag/v1.0.0b6). Choose the ZIP for the app with its own stapled notarization ticket. The same ZIP powers Homebrew and in-app updates.

1. For a manual install, expand `ExchangeMail-1.0.0b6-arm64.zip` and drag **Exchange Mail Beta** to Applications. Use your own Applications folder if you cannot write to the system one.
2. Open the installed copy. If you see **Upgrade from Homebrew**, follow the migration steps below. Otherwise continue with setup.
3. Use a profile already on the Mac or choose a new name such as `work` and enter your authorized Microsoft public application ID. Device sign-in is the default. Follow Microsoft's prompt, using only the code shown by the app. Do not share the code in chat.
4. Choose what to share. A new named profile stays private until you grant access. **Read mail** allows inspection. **Read and draft** adds drafts and replies. **Manage mail** includes moves, deletions, flags and categories. Saving attachments to disk and requesting sends have their own controls. Enable notifications if you want banners for send requests.
5. Set a signature with optional embedded PNG. You can apply one signature to both message types or configure New mail and Replies independently. The preview blocks hosted images.
6. Choose on-demand or background sync. Select Inbox plus folders to add paths such as Archive. All available history can take considerable time and space. Downloads run through the existing sync worker. Visit **Sync & storage** for progress, errors and approximate payload size. Pausing leaves your cache in place. Sync Inbox now refreshes the recent Inbox window.
7. Select Codex, Claude Code or Claude Desktop to add the user-wide `outlook-beta` MCP server. Restart selected hosts once and ask them to list accounts with `outlook-beta`. You can skip registration and use the menu bar alone.
8. Choose whether to open at login and automatically install new betas. Both switches start off. Look for the envelope in the menu bar. Closing the window leaves the app running.

When the beta first opens an existing profile, macOS may ask **Exchange Mail Beta** for access to `exchange-mail` and `exchange-mail.cache`. These protect your login and local cache. The separate Homebrew CLI can still appear as Python. Deny unexpected requests.

Click the menu bar envelope to check sync, switch accounts or review a send request. Click **Unread in Inbox** or **Drafts** to open that list in the local cache. **Browse cached mail** resets the filters. The envelope briefly moves when a new approval arrives.

Move the pointer to tilt the envelope in setup or steer the paper plane in the menu. The circular pause button in either view pauses animation in both for this session. Both follow macOS Reduce Motion. To revisit onboarding, choose **General & updates → Run setup again**.

## Upgrade from Homebrew

1. Keep the stable CLI installed. Finish any pending approvals and quit the AI apps you want to move.
2. On first launch, the app looks for standard Homebrew `outlook` entries and active sync jobs. To check again later, choose **General & updates → Run setup again**.
3. Review the list. Uncheck anything you want to leave with the CLI. Automatic beta updates are preselected on this screen and apply only when you choose **Upgrade selected**. **Skip migration** leaves these settings alone.
4. Click **Upgrade selected** once. The app updates each selected connection in place, preserving its `outlook` name and permissions. Selected jobs restart under the app with the existing history, folders and attachment preferences. No cache copy or separate mailbox login is needed for a valid session.
5. Reopen selected apps and ask them to list accounts. Review outgoing sends in the menu bar app. If something changed while you were reviewing, click **Refresh** and review the list again.

Only standard live registrations qualify. Pinned accounts, offline or custom configurations, duplicate beta registrations and inactive jobs stay in place. If nothing qualifies, normal setup opens. Use **Use existing settings** to browse with your current profile without making a second connection.

Installation alone leaves stable registrations and running chats unchanged. Beta sessions use their own shared worker. Connections left with the CLI keep their existing confirmation paths. Disable duplicate connections in the host if you want only the beta review window.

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

For a manual cask update, quit the app, then run `brew update && brew upgrade --cask --greedy-auto-updates d0lb33/mail/exchange-mail-beta`. The stable CLI is upgraded separately.

To remove the app, first switch app-managed background sync to On demand or reapply it with the stable CLI. Turn off Open at login. Remove any `outlook-beta` entry you added. For migrated `outlook` entries, restore the CLI command and arguments from `exchange-mail-mcp --print-config` before removing the app. Quit the app and run `brew uninstall --cask d0lb33/mail/exchange-mail-beta` or move a manually installed copy to Trash. This keeps the CLI's shared profiles, permissions and cached mail.

## Development

See [beta packaging and updates](../RELEASING.md#desktop-beta). Native views in `Sources/` use a local subprocess bridge in `exchange_mail/desktop.py`. The app requests only the data needed for the current view. The worker uses a separate in-memory review channel in `exchange_mail/desktop_review.py`. The CLI and shared client still own mailbox behavior.

To inspect the UI with synthetic data, build with the DEBUG flag. The release executable excludes the fixture screens.

```sh
mkdir -p dist/beta/screens
swiftc -swift-version 5 -D DEBUG -target arm64-apple-macosx14.0 -parse-as-library \
  native/Sources/*.swift -o dist/beta/Debug
dist/beta/Debug --snapshot "$PWD/dist/beta/screens"
```

Use `--upgrade` to preview the migration page, `--dark` for dark mode and `--compact --still` for a static 970 × 650 window. To record the six steps at 30 fps with simulated cursor movement, run the following with ffmpeg installed.

```sh
mkdir -p dist/beta/motion
dist/beta/Debug --snapshot --motion --dark "$PWD/dist/beta/motion"
ffmpeg -framerate 30 -i dist/beta/motion/frame-%04d.jpg -c:v libx264 -pix_fmt yuv420p -crf 16 -movflags +faststart dist/beta/Setup.mp4
```

For the eight-second menu bar preview, replace `--motion` with `--tray`, use a separate empty frame directory and change the output filename to `Menu-Bar.mp4`.
