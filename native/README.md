# Baton for Mac

## Microsoft 365

Choose **Microsoft 365**, name the profile and click **Sign in with Microsoft**.
The app defaults to device-code sign-in with the
[Microsoft Outlook client ID](../README.md#outlook-application-compatibility-note).
Use **Advanced settings** to enter an authorized **Application (client) ID**,
specify a directory or change the sign-in method. Clear the client ID to return
to the Outlook default. Reconnecting keeps the saved client and directory IDs.

## Writing Style

Choose a mailbox, then **Settings → Writing Style**.
Use **Import…** to load a guide or **Learn my writing style** to ask a
connected agent for a proposal. Importing changes only the editor until
you save. The learning prompt copies only instructions, the account label
and the selected range. Review the [sampling limits and privacy guidance](../README.md#writing-style)
before approving access to Sent excerpts.

## Gmail and Yahoo Mail

1. In **Accounts**, select **Add mailbox…**, then **Add another mailbox** if prompted. Choose **Gmail** or **Yahoo Mail**.
2. Choose a new profile name and enter the email address for that provider. Enter an app password only in the secure field and select **Connect Gmail** or **Connect Yahoo Mail**.
   - For Gmail or Google Workspace, enable 2-Step Verification and [create a Google app password](https://myaccount.google.com/apppasswords). Your organization may restrict this option.
   - For Yahoo, Ymail or Rocketmail, create an app password in Yahoo Account Security.
3. Choose **Keep private and continue** to use the mailbox yourself. To share, choose read, draft or management access. Enable requests to send and disk export separately. Each send needs your approval. Revoke this in **Accounts → Stop sharing…**.
4. Choose signatures for new mail and replies. Under **Background sync**, select on demand, Inbox or Inbox plus additional folders. Automatic sync can download bodies and attachments while the app is closed.
5. In **Mail**, select **Inbox** and use the toolbar refresh button to sync recent messages. Open a message to load the formatted copy without marking it read. Select an attachment to fetch it. Search here covers downloaded content. For live search use the CLI or MCP for [Gmail](../README.md#gmail) or [Yahoo](../README.md#yahoo).

The app stores the login encrypted with a Keychain-protected key. **Sign in again…** accepts a replacement app password for the same address and keeps sharing settings. When reviewing a send request, editing creates a replacement draft and requires fresh approval. If the server delays notifications, Baton also checks for changes periodically. The app keeps the existing bundle path and MCP registration name for upgrades.

## Baton for Mac

Baton runs in the menu bar on Apple silicon and macOS 14 or later.
It includes the CLI, MCP server and Python runtime. Outlook can stay closed.

## Install the app

Download the **arm64 ZIP** from the [latest release](https://github.com/d0lb33/Baton/releases/latest).
Unzip it, drag **Exchange Mail** to Applications and open it there.
Alternatively, install the same signed and notarized app using Homebrew.

```sh
brew install --cask d0lb33/mail/exchange-mail-app
open "/Applications/Exchange Mail.app"
```

If Homebrew asks for trust, review the [cask](https://github.com/d0lb33/homebrew-mail/blob/main/Casks/exchange-mail-app.rb).
If you already installed the ZIP, use the app’s updater.

## First launch

1. If you see **Upgrade from Homebrew**, follow the [migration steps](#upgrade-from-homebrew) below.
2. Use a profile already on the Mac or choose a new name such as `work` and choose your provider. For Microsoft 365, enter an optional client ID in **Advanced settings** or use the default. Follow Microsoft's prompt, using only the code shown by the app. Do not share the code in chat.
3. Choose what to share. A new named profile stays private until you grant access. **Read mail** allows inspection. **Read and draft** adds drafts and replies. **Manage mail** includes moves, deletions, flags and categories. Saving attachments to disk and requesting sends have their own controls. Enable notifications if you want banners for send requests.
4. Set a signature with optional embedded PNG. You can apply one signature to both message types or configure New mail and Replies independently. The preview blocks hosted images.
5. Choose on-demand or background sync. Select Inbox plus folders to add paths such as Archive. All available history can take considerable time and space. Downloads run through the existing sync worker. Visit **Sync & storage** for progress, errors and approximate payload size. Pausing leaves your cache in place. Sync Inbox now refreshes the recent Inbox window.
6. Select Codex, Claude Code or Claude Desktop to add the user-wide `outlook` MCP server. Restart selected hosts once and ask them to list accounts with `outlook`. You can skip registration and use the menu bar alone.
7. Choose whether to open at login and automatically install updates. Both switches start off. Look for the envelope in the menu bar. Closing the window leaves the app running.

When the app first opens an existing profile, macOS may ask **Baton** for access to `exchange-mail` and `exchange-mail.cache`. These protect your login and local cache. The separate Homebrew CLI can still appear as Python. Deny unexpected requests.

Click the menu bar envelope to check sync, switch accounts or open **Approvals**. Click **Unread in Inbox** or **Drafts** to jump to that list. **Browse cached mail** resets the filters. The envelope briefly moves when a new approval arrives.

Move the pointer to tilt the envelope in setup or steer the paper plane in the menu. The circular pause button in either view pauses animation in both for this session. Both follow macOS Reduce Motion. To revisit onboarding, choose **General & updates → Run setup again**.

## Upgrade from Homebrew

1. Keep the stable CLI installed. Finish any pending approvals and quit the AI apps you want to move.
2. On first launch, the app looks for standard Homebrew `outlook` entries and active sync jobs. To check again later, choose **General & updates → Run setup again**.
3. Review the list. Uncheck anything you want to leave with the CLI. Automatic stable updates are preselected on this screen and apply only when you choose **Upgrade selected**. **Skip migration** leaves these settings alone.
4. Click **Upgrade selected** once. The app updates each selected connection in place, preserving its `outlook` name and permissions. Selected jobs restart under the app with the existing history, folders and attachment preferences. No cache copy or separate mailbox login is needed for a valid session.
5. Reopen selected apps and ask them to list accounts. Review outgoing sends in the menu bar app. If something changed while you were reviewing, click **Refresh** and review the list again.

Only standard live registrations qualify. Pinned accounts, offline or custom configurations, and inactive jobs stay in place. If nothing qualifies, normal setup opens. Use **Use existing settings** to browse with your current profile without making a second connection.

Installation alone leaves stable registrations and running chats unchanged. App sessions use their own shared worker. Connections left with the CLI keep their existing confirmation paths. Disable duplicate connections in the host if you want only the app review window.

**Settings are shared.** The app uses the CLI's Keychain-backed profiles, encrypted SQLite cache, managed permissions, signature settings and one sync job per account. Saving access changes affects other managed clients, including stable. Pinned servers retain their independent access. Applying sync settings points that account's login job at the app. Use **Keep current settings and continue** to leave the existing job alone. Stop sharing revokes managed access and keeps local sign-in, sync and cached mail.

For a clean evaluation with a fresh profile, run the app executable with a dedicated absolute `EXCHANGE_MAIL_STATE_DIR`. The GUI's preferences and agent configuration files are still per Mac user. Do not register hosts from a temporary location.

## Mail and send review

- Select **Inbox**, **Drafts**, **Sent Items**, **Flagged** or **All Mail**. Find nested folders by name or path. The refresh arrows beside **Folders** load the directory from the selected provider. The toolbar refreshes recent messages for a specific folder, or reloads local results in aggregate views. Sidebar counts use the cache.
- Press Command-F to search all cached mail, or use the search box within one folder. For Outlook use [local search syntax](../README.md#live-outlook-search-and-sync). Gmail and Yahoo cached search matches literal text. The cache can omit older or unsynced mail. **Drafts** opens a recent Outlook window of up to 100 items. Choose **Cached** for older local copies, which can include stale drafts.
- Selecting a message shows cached text while the app requests a fresh formatted copy. Opening a message leaves read state unchanged. Remote images are blocked by default. **Load remote images** permits up to 40 eligible HTTPS images for the displayed message. Loading can tell image hosts your IP address and that you opened the mail. Reopening or refreshing resets that choice. Agent approvals always block remote images.
- Click a file to preview images, PDFs or text, or save it. Uncached files are downloaded on request. App previews and exports are limited to 32 MiB per file.
- Use the tag, envelope and flag buttons in the reader to change categories, read state or follow-up flags. **Settings** (Command-comma) replaces the folder list with the settings pages. **Mail** returns to the last folder. Command-1 opens mail and Command-2 opens **Approvals**. **Flagged** filters the local cache. Refresh older folders to obtain flag data. Missing state stays unknown.
- **Compose** (Command-N), **Reply** and **Reply All** save Markdown drafts with your configured signature. Check the proposed audience before saving replies. Select a draft for **Edit** (plain text) or **Review & send**. Add missing recipients to existing drafts in your provider’s app. **Review & send** opens the draft in **Approvals** with addresses, files, links and the formatted preview. Edit it there or choose **Send**, then confirm. Baton checks the draft again before one submission attempt. Check Sent Items if the result is uncertain. Manual actions in the app are separate from permissions granted to AI agents.

### Requests from AI apps

- Every request that needs your decision opens a time-limited item in **Approvals**: sending a draft, moving mail or folders to Deleted Items or Trash, deleting a category, saving or clearing a writing style, and sharing redacted Sent excerpts. A notification or the envelope badge leads there. Several waiting requests appear as tabs above the review. Client names are supplied by the requesting host. They are labels, not proof of identity.
- For a send, review the sender, recipients, Bcc, links, attachments and body.
- The formatted preview uses WebKit with scripts and network loads blocked. It reconstructs supported email HTML and inline styles. Small embedded images can render. Remote images, unsupported CSS and differences in Outlook renderers can change the appearance. Check the Text view and link list as well.
- **Reject** retains the draft. **Edit** changes the subject and the authored text in place. **Save and preview** saves a replacement draft and shows it for review again, so you always approve the exact message. The quoted thread and attachments stay as they were. For rich edits, ask the agent to revise the draft or use your provider’s app. **Send** asks for explicit confirmation, reopens the selected profile, checks permissions, compares the saved draft and attempts submission once.
- The requesting agent receives the result. If you edited the message, the result includes `edited_in_baton`, the final subject and text and the new draft reference, so the agent knows what was sent. Never retry a send with an uncertain outcome.
- Deletion requests list the affected messages or folders. **Keep** cancels. Writing-style requests open the proposed guide in an editor. Saving an edited version tells the agent with `edited_in_baton`. Sent-sample requests show the account and period before anything is shared.
- Closing the app, a dropped review connection or the 115-second deadline declines an outstanding request. The app must be running to approve. Connections registered with `--confirmation desktop` never fall back to a Mac dialog.

## Updates and removal

In **General & updates**, choose your update channel and whether to install
updates automatically. These settings are independent.

| Channel | What the app offers |
| --- | --- |
| **Stable** (default) | Official releases only |
| **Beta** | The newest eligible preview or official release |

You can change channels without signing in again. Returning to Stable from a
newer preview waits for a newer official build. Baton never downgrades.
Automatic checks run daily when the app is open and idle. Finish pending
approvals before updating. To update on demand, click **Check for updates**
and then **Update and reopen**. The app verifies the signed manifest and ZIP,
checks the new app and reopens it. If your AI app still reports an older
version, reconnect its Outlook server.

For a manual Homebrew update on Stable, quit Baton first.

```sh
brew update && brew upgrade --cask --greedy-auto-updates d0lb33/mail/exchange-mail-app
```

The cask follows Stable. Use the in-app updater for Beta. The standalone CLI
formula is managed separately.

Before removing the app, switch app-managed sync to On demand or reapply
sync with the CLI. Turn off Open at login. Remove app-based `outlook`
registrations or restore the CLI command using `baton-mcp --print-config`.
Quit the app and run `brew uninstall --cask d0lb33/mail/exchange-mail-app`
or move a manual installation to Trash. Profiles and cached mail remain on disk.

## Development

See the [release guide](../RELEASING.md). SwiftUI views in `Sources/` use
[desktop.py](../exchange_mail/desktop.py) over a local subprocess bridge.
The worker uses a private review channel in
[desktop_review.py](../exchange_mail/desktop_review.py).
