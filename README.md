# Baton for Mac · 1.1 beta

Baton is the new name for Exchange Mail. **Baton 1.1 Beta 1** adds Gmail,
Yahoo Mail and Ymail alongside Outlook.

**Already using Exchange Mail?** Open **General & updates**, choose **Beta**
and click **Check for updates**. Your existing Outlook profile and agent
registrations carry over. New mailboxes start private. Switching back to
Stable waits for a newer stable release.

**New to Baton?** [Download the beta for Apple silicon](https://github.com/d0lb33/exchange-mail-mcp/releases/download/v1.1.0b1/ExchangeMail-1.1.0b1-arm64.zip),
unzip it and move **Exchange Mail.app** to Applications. It opens as Baton.
Select **Beta** in **General & updates** to keep receiving previews.
[Exchange Mail 1.0](#exchange-mail-10-for-mac) remains the stable Outlook release.

## Outlook setup in 1.1 Beta 2

Select **Microsoft 365**, choose a profile name and click **Sign in with
Microsoft**. Baton uses the [Microsoft Outlook client ID](#outlook-application-compatibility-note)
and device-code sign-in by default. To use your own authorized registration,
open **Advanced settings** and enter its **Application (client) ID**.
Clear the field to restore the default. Reconnecting an existing profile
keeps its saved client and directory IDs.

## Writing Style in 1.1 Beta 2

Choose a mailbox in **Settings → Writing Style**. Type a guide or import a
UTF-8 Markdown or text file. Set a preferred message format, add a short
summary and click **Save writing style**. Each guide stays encrypted locally
and belongs to that profile and mailbox. Use **AI preview** to review the
text before sharing. Disabling keeps the guide locally and hides it from
future agent reads. Clearing removes it. Neither action changes saved
drafts or removes information already shared in a chat.

**To learn from Sent mail**, expand **Learn my writing style** and copy the
request into a connected AI chat. Or choose the MCP prompt
`learn_email_style` and give it the account label. In a chat without a
prompt picker, ask “Learn my writing style for work from the past year
using Baton’s analyze_writing_style. Show me the guide before saving.”

1. Review the account and period before approving the sample. Choose the
   past 365 days, the latest 100 or 500 Sent candidates, or up to 366
   calendar days inclusive. Dates use the Mac's local time.
2. Baton checks Sent online and uses the encrypted cache. A date range
   samples up to 100 summaries in each of up to four parts of the period.
   A run can fetch up to 24 additional messages. It shares statistics and
   up to 24 distinct excerpts (1,200 characters each, 18,000 total).
   Coverage depends on available search results and verified sender details.
3. Review the agent's summary, examples and proposed guide. Ask for edits.
   Approve saving separately. Repeat the process when your style changes.
   Your connected agent does the analysis. Baton needs no separate AI key.

**Privacy** · Baton checks your sender address and the Sent folder, strips
recognized signatures and quotes, skips suspected automated and high-risk
messages and masks common identifiers. Redaction can miss names, private
facts and unfamiliar quote formats. Approve only if the agent may see
these excerpts. The learning tool excludes attachments from its output.
Learning never runs in the background or sends mail.

### CLI and MCP

```sh
./mail --account work writing-style set --file guide.md --preferred-format plain \
  --summary "Start with the decision. Keep routine replies short."
./mail --account work writing-style show
./mail --account work writing-style disable
./mail --account work writing-style enable
./mail --account work writing-style clear
```

Use `--file -` for stdin. Guides allow 65,536 characters, summaries 500.
`set` keeps unspecified fields. A new guide starts enabled unless you pass
`--disable`. The original file and terminal output remain your responsibility.

Managed MCP clients need draft or write access for Writing Style.
`list_accounts` and `preview_reply` carry the enabled summary and preferred
format. `get_writing_style` reads the full enabled guide. Call
`analyze_writing_style` only when asked to learn or refine, with
`period` set to `year` (default), `last_100`, `last_500` or `custom` with
`start_date` and `end_date` in YYYY-MM-DD format. The user reviews sample
sharing and changes via `set_writing_style` or `clear_writing_style` separately.

A message-specific request overrides the account preference. The agent
writes the body and chooses `body_format`. Baton does not rewrite text
you supply. Keep [signatures](#email-signatures) separate and avoid
repeating a closing already included in the configured footer.

## Try Gmail in the beta

Choose **Gmail** in [Baton for Mac](native/README.md#gmail-and-yahoo-mail-in-the-11-beta).
Enable 2-Step Verification and [create a Google app password](https://myaccount.google.com/apppasswords)
named Baton. Some work, school and high-security accounts do not offer
[app passwords](https://support.google.com/accounts/answer/185833).
Use the Gmail or Workspace address that issued the password. Enter the password
only in Baton's secure field or at the hidden Terminal prompt. Keep it out of
chat, command arguments and MCP settings.

From the beta source checkout, run `uv sync --all-packages --locked` first.
The optional test opens Inbox read-only and forgets the login. Connecting
saves a private encrypted profile on this Mac. Each command uses that profile.

```sh
./mail gmail test
./mail --account google gmail connect
./mail --account google folders
./mail --account google inbox --limit 5
./mail --account google --json search 'newer_than:30d has:attachment' --fields subject,from,email_id,gmail_labels,gmail_thread_id
```

- Live searches accept [Gmail operators](https://support.google.com/mail/answer/7190).
  The default scope is All Mail. Choose `--folder spam` or `--folder trash`
  explicitly to search either. `--offline search` matches literal text in
  downloaded mail and deduplicates label views. Check `coverage.query_mode`
  and follow `coverage.next_offset` in JSON.
- Save the **account and email_id** together. The Gmail reference works
  across labels within that profile. A numeric `local_id` identifies one
  label view. Use a current local ID for changes. To open a conversation,
  replace 42 in `./mail --account google thread 42` with its local ID.
  This searches All Mail by Gmail thread ID. Add `--offline` before
  `thread` for cached mail. MCP uses `list_thread` with `source=local`
  for the same offline behavior.
- Use `create_folder` and `rename_folder` for custom labels and
  `set_category` or `set_categories` to add or remove an existing label by
  exact path. Moving to Archive removes Inbox membership and preserves
  custom labels. Deleting messages requires review and moves them to
  Trash. Label deletion is unavailable.
- The [draft and send examples](#compose-and-send) below also work with
  `--account google`. Review each SMTP send. After editing a draft, use
  the replacement ID and revision. To mirror Gmail history, `mirror --folder all`
  visits All Mail once plus visible Spam and Trash. Mirror a particular
  label separately to populate its own offline view.
- For ongoing Gmail updates, use the default IMAP IDLE mode with change
  checks. Gmail can delay or omit push notifications, especially for label
  edits. Try `./mail --account google watch --live` in Terminal and stop
  with Ctrl-C. Use `./mail --account google changes` to inspect the local
  event log. The default listener updates the latest 20 Inbox summaries.
- MCP sharing and automatic sync are separate opt-ins. Use Baton for Mac
  to grant permissions or run `./mail --account google gmail share` for
  read-only agent access. Use `gmail unshare` with the same account to
  revoke it. If the app password changes, use `gmail reconnect` with the
  original account and email address.

## Try Yahoo in the beta

In [Baton for Mac](native/README.md#gmail-and-yahoo-mail-in-the-11-beta), choose
**Yahoo Mail** during setup. Use a separate named profile such as
`personal`. Generate an app password for Baton in Yahoo Account Security
and enter it only in the app or the hidden local CLI prompt. Keep your
regular password, app password and login codes out of chat.

For a source checkout on macOS, run these commands from the repository root.
Use your Yahoo, Ymail or Rocketmail address in place of the example.

```sh
uv sync --all-packages --locked
./mail yahoo test --email name@ymail.com
```

The test opens Inbox read-only and saves nothing. To keep a private login
on this Mac, connect the profile, then use the same account for every call.

```sh
./mail --account personal yahoo connect --email name@ymail.com
./mail --account personal folders
./mail --account personal inbox --limit 5
./mail --account personal search --folder inbox --unread 'receipt'
./mail --account personal --offline search 'receipt'
```

### Read and search Yahoo

Use the returned message numbers with `read`, `read-many`, `attachments`,
`download` and `thread`. Reads preserve the unread flag. Keep each
`local_id` with its account. The optional `email_id` is bound to the
profile, folder and UID. Refresh it after a move or folder rename.
Thread lookup uses cached Message-ID and References headers.

Live search uses literal text. Combine `--from`, `--subject`, `--unread`,
`--after`, `--before` and `--time-zone` as needed. All-folder search starts
with Inbox, Archive and Sent, then visits the other selectable folders
in path order, including Trash and Spam. Results use descending UID within
each folder. Use `--folder` when you know it. Follow `coverage.next_offset`
in JSON. Offline searches cover cached content only. The
`--has-attachments` filter requires local search and known MIME details.
A full message including encoded attachments is limited to 24 MiB.

### Compose and send

These examples use a placeholder address and message number. Substitute
your own values. Use a new request ID for each distinct draft.

```sh
./mail --account personal --allow-writes draft --request-id note-1 --to person@example.org --subject Note --markdown --body 'A **short** note.'
./mail --account personal reply 42 --all --preview
./mail --account personal --allow-writes reply 42 --all --request-id reply-1 --body 'Thank you!'
./mail --account personal drafts
```

Repeat `--attach FILE` on draft or reply to save files together with the
message. Set separate signatures for new messages and replies in Baton.
Use `--markdown`, `--body-format html` or plain text. Editing or changing
attachments saves and verifies a replacement before removing the previous
draft. **Use the newest local ID and draft revision** from the result.

```sh
./mail --account personal --allow-writes --allow-send send-draft DRAFT_ID --expected-revision REVISION
```

Review the sender, all recipients, links, attachments and text before
approving. An edit requires a new review. Baton refuses MIME it cannot
safely reconstruct. If delivery is uncertain, check Sent and the recipient
before any further action. Never blindly retry a send. A draft cleanup
warning after SMTP acceptance does not mean the email failed.

### Background sync

Run `./mail --account personal sync-settings` to choose on-demand access,
background Inbox sync or additional folders. Background sync starts at
login and can cache bodies and attachments. For a temporary listener use
`./mail --account personal watch --live` and stop with Ctrl-C. Manual
workers use `daemon start`, `daemon status` and `daemon stop` on that profile.

Baton listens using IMAP IDLE. During quiet periods it checks available
change counters about every 15 seconds. It reconciles the latest 20
summaries on a notification, counter change, reconnect or after about
90 seconds. Additional folders refresh about every 90 seconds. If IDLE
is unavailable, the listener falls back to polling. `--push-only`
disables fallback polling and counter checks, keeping periodic renewal.
`changes` reports entries, updates and exits from the recent window.
Leaving that window does not prove deletion. Delivery can be delayed.

```sh
./mail --account personal sync --limit 20 --attachments
./mail --account personal mirror --folder all --max-requests 50
./mail --account personal mirror --folder all --status
```

Repeat the mirror command to continue. Omit the budget to run until
caught up. Yahoo budgets count messages allocated to batches. Add
`--attachments` for file contents or `--summaries-only` for headers.
Each folder, date range and download mode has its own checkpoint.
History can use significant disk space. Mirror dates use the IMAP server day.

### Give agents access

**Sharing is optional.** New profiles are private. Use **Agent access**
in Baton or `./mail --account personal manage connect` to choose read,
draft or mail management access. Sending always needs a separate grant
and approval for each message. Disk export has its own switch.
`./mail --account personal yahoo share` is the read-only shortcut.
Run `./mail --account personal permissions` to review an existing grant.

Use the shared, managed MCP server. Start with `list_accounts` and use the
canonical label on each call. Check the account's tools before writing.
Use `preview_reply`, `create_reply_draft` and `send_draft` with the latest
`local_id` and `expected_revision`. For file reuse try `attach_from_message`.
Management includes bulk moves, flags, read state, custom folders and
confirmed moves to Trash. Yahoo keywords depend on the folder's writable
flags. Outlook color catalogs and query syntax are Exchange-specific.

Use `./mail --account personal yahoo unshare` to revoke managed access.
This keeps the encrypted login and cache. To rotate the app password, run
`./mail --account personal yahoo reconnect --email name@ymail.com` with
the original address. Reconnecting preserves the account and sharing settings.

The beta includes `baton` and `baton-mcp` entry points. Existing
`exchange-mail` commands, the `outlook` registration, local state directory
and the `Exchange Mail.app` bundle path are preserved for upgrades. A separate
Git worktree still uses the same local state by default. To isolate development
from an installed copy, set `EXCHANGE_MAIL_STATE_DIR` to a dedicated absolute
directory outside the checkout for every beta process.

## Exchange Mail 1.0 for Mac

Use Outlook mail with Claude Desktop, Claude Code and Codex. The menu bar
app brings together your cached mail, background sync, account permissions
and send approvals. Search a mailbox, draft a formatted reply or save an
attachment from your AI app. You review each outgoing message before it sends.

**[Download Exchange Mail for Apple silicon](https://github.com/d0lb33/exchange-mail-mcp/releases/download/v1.0.3/ExchangeMail-1.0.3-arm64.zip)** · [Latest release](https://github.com/d0lb33/exchange-mail-mcp/releases/latest) · [Mac guide](native/README.md) · [CLI](#install-the-cli)

Open the envelope to browse Inbox, Drafts, Sent Items, Flagged and your
folders. Select a message for a formatted reading pane. **Compose**, **Reply**
and **Reply All** save unsent drafts. Open **Drafts** and choose **Review &
send** to approve one exact message. [Mail and send review](native/README.md#mail-and-send-review)

## Install on a Mac

Use macOS 14 or later on Apple silicon. The signed, notarized app includes
the CLI, MCP server and runtime. It works with Outlook closed.

1. Download the ZIP above, unzip it and drag **Exchange Mail** to Applications.
   Open it there. Look for the envelope in your menu bar.
2. Select an existing profile or enter your authorized Microsoft application
   ID and follow the device sign-in prompt. Keep the sign-in code private.
3. Choose what agents can access. Start with read access, then enable drafts,
   mail management, attachment downloads or send requests as needed.
4. Set a signature and choose which folders to sync. Select Claude Desktop,
   Claude Code or Codex, then reopen the selected apps once.
5. Ask your agent, “List my Outlook accounts and show the five newest Inbox
   messages without marking them as read.”

Prefer Homebrew? Install the same app with these commands, then open the
envelope and follow setup. Use just one installation method.

```sh
brew install --cask d0lb33/mail/exchange-mail-app
open -a "Exchange Mail"
```

### Already using the Homebrew CLI?

Keep the CLI installed. Finish pending approvals, quit the AI apps you want
to connect, then install and open Exchange Mail. On **Upgrade from Homebrew**,
review your connections and sync jobs and click **Upgrade selected**. Reopen
your AI apps once. Standard `outlook` connections keep their names and access.
A valid login, cached mail and signatures carry over. [Migration details](native/README.md#upgrade-from-homebrew)

To stay terminal-only, run `brew update && brew upgrade d0lb33/mail/exchange-mail`.
This updates the CLI without installing the Mac app.

### Updates

Open **General & updates** from the menu bar. **Stable** is the default.
Enable **Automatically install updates when idle** for daily checks, or click
**Check for updates** yourself. Choose **Beta** to include previews. Both
channels use the same app and settings. Returning to Stable waits for the
next newer official release.

Updates come from GitHub Releases. Starting with 1.0.1 the app, CLI and MCP
server use GitHub’s repository ID to find the current project name. No GitHub
account or update settings change is needed.

### Compatibility

This independent client uses the experimental Outlook Hx service channel.
Testing has been limited to one Microsoft 365 account. Tenant policies and
service changes can affect compatibility. Use only accounts and application
registrations you are authorized to use.

## Install the CLI

Use macOS Sonoma or newer and [Homebrew](https://brew.sh/). Quit the
apps you plan to connect. Review the [formula](https://github.com/d0lb33/homebrew-mail/blob/main/Formula/exchange-mail.rb)
before trusting it. Run these commands in Terminal.

```sh
brew install d0lb33/mail/exchange-mail
exchange-mail setup
```

Homebrew may ask you to trust this formula during installation.
The formula installs both the CLI and MCP server. No checkout, Python setup
or running Outlook app is required. For development builds and local tap
testing, see the [release guide](RELEASING.md).

### Sign in and connect your apps

Run `exchange-mail setup` in Terminal. On a fresh install, running
`exchange-mail` alone starts the same wizard. You can finish the entire
setup before opening Claude or Codex.

1. At the application ID prompt, press Enter for Microsoft Outlook if
   authorized, or enter another authorized application ID. Follow the
   Microsoft sign-in instructions in Terminal and complete sign-in in your
   browser. Keep your device code out of chat.
2. Once signed in, choose **1** for Claude Desktop, **2** for Claude Code
   or **3** for Codex. Enter several numbers separated by commas, **A** for
   all detected apps, or press Enter to skip registration.
3. Choose access for this mailbox across all connected apps. Press Enter for
   read-only access. Choose **2** to edit drafts, **3** to manage mail
   including deletions, **4** to also send with individual confirmation,
   or **5** for drafts and confirmed sends without other mailbox management.
4. Press Enter to allow attachment downloads to `~/Downloads/Exchange Mail`,
   or enter **n** to disable file export. Saved files are outside the
   encrypted cache. File export and background caching are separate choices.
5. If you connected apps, optionally give the first mailbox a name such as
   `Work` or `School`. Its CLI label stays `default`.
6. Choose a [sync mode](#background-inbox-updates) for this mailbox.
   Background Inbox and 30 days of history are suggested. Confirm in
   Terminal to start automatic sync. Pressing Enter at final approval
   leaves sync unchanged.

Reopen your apps and ask “List my Outlook accounts” to verify the connection.
To add more mailboxes later, see [multiple accounts](#multiple-accounts).

### Change mailbox permissions

Run `exchange-mail permissions` or ask “Help me change permissions for
my Work mailbox.” You can also use `exchange-mail permissions Work` with a
label, alias or address. The `manage_permissions` MCP tool opens the same
local review. Select a mailbox, check its address, choose access and
downloads, then approve the summary in Terminal. Enter at the final
prompt cancels. The agent cannot supply permissions or approve them via MCP.

Changes apply to that mailbox across all connected multi-account apps
on the next request. No restart or new sign-in is needed. Ask the agent
to list accounts to verify. Each send still requires separate confirmation.

### Register additional apps

Use `exchange-mail setup --agents-only` to register apps without signing in.
Use `exchange-mail setup --skip-agents` to sign in without registering apps.
An existing multi-account server can see the default login unless you disconnect it.

For scripts you can register specific apps directly, for example

```sh
exchange-mail-mcp --install-agents claude-desktop
exchange-mail-mcp --install-agents codex claude-code
```

Manage downloads per mailbox with `exchange-mail permissions`.
The default destination is `~/Downloads/Exchange Mail`. Override it
with `--download-dir PATH`. Setting a directory alone grants no mailbox access.
The CLI's `download` command accepts `--dir PATH`.

The installer checks for conflicts before editing user settings. A matching
entry is left in place. Review any conflicting server manually. For other
clients or manual configuration use `exchange-mail-mcp --print-config`.
Restart the apps after registration. Ask for `list_accounts`, then
`mail_status` for the chosen account to verify permissions and available tools. Use only trusted
clients. See [local storage](#sessions-and-local-data) and the
[release guide](RELEASING.md).

## Extending the CLI and MCP server

The [research log](capture/HX.md) and [original review](capture/HX-REVIEW.md)
are public. Keep account information, raw traffic, mailbox data, device identifiers
and signing material out of issues, pull requests and commits. See the
[GitHub release guide](RELEASING.md#github-actions-releases) for stable and beta releases.

Start with [AGENTS.md](AGENTS.md) for the development workflow. The
[Hx protocol map](capture/PROTOCOL.md) connects wire operations to code,
tests and public tools. The [mitmproxy runbook](capture/README.md) covers
Outlook-only diagnostics, offline analysis and how to investigate a new
action. [Dated evidence](capture/HX.md) records what each experiment proved.
Outlook and mitmproxy are optional for normal CLI and MCP use.

## Quick start for Outlook and AI agents

From the checkout, install both packages and run setup in a terminal.

```sh
uv sync --all-packages --locked
./mail setup
```

If you installed the two Python packages together, use `exchange-mail setup`
in their environment. On first use, press **Enter** to accept the Outlook
client ID shown at the prompt, or supply another authorized Microsoft Entra
**Application (client) ID**. Setup then displays a Microsoft
device code and sign-in URL. Complete the sign-in in your browser.
Only enter the public application ID at the CLI prompt. Sign in directly
with Microsoft. Never paste a password, token or client secret into an AI chat.

Device code is the setup default. Use `./mail setup --browser` for a
localhost redirect if supported by your registration. For named profiles
use `./mail --account work setup`. Each profile reuses its saved client ID
and tenant. The lower-level `./mail login` command keeps its browser default
and `./mail login --hx --device` continues to work. When running without a
terminal or with `--json`, supply `--client-id` on first setup. The MCP server
never prompts on its protocol stream.

### Outlook application compatibility note

The interactive setup default is the Microsoft Outlook native application
ID `d3590ed6-52b3-4102-aeff-aad2292ab01c`.
[Microsoft identifies this registration in its Exchange documentation](https://learn.microsoft.com/en-us/exchange/plan-and-deploy/post-installation-tasks/enable-modern-auth-in-exchange-server-on-premises).
Microsoft owns that registration. The original local test established
access for one account. It provides no assurance of
authorization, support or continued availability for another application or
tenant. Use a registration you are authorized to use. A successful Microsoft
sign-in alone does not establish Hx access.

In the interactive CLI, press Enter at the first setup prompt to use Outlook.
An explicit `--client-id` takes precedence over the prompt or saved profile.
In the Mac app starting with 1.1 Beta 2, leave the client ID blank in
**Advanced settings** to use Outlook for a new profile.

### Using the signed-in profile

Live Hx is the default. The equivalent explicit forms are `--outlook` and
`--hx-session live`. Use `--offline` or `--hx-cache` for the selected account’s
SQLite cache. Use `--hx` before a command for an imported Hx snapshot.
The following examples use message numbers from the first listing.

```sh
./mail accounts
./mail inbox --limit 10
./mail read 12 --links
./mail read-many 12 15 --limit 2048
./mail attachments 12
./mail download 12 --skip-inline
./mail --hx-cache folders
./mail --allow-writes mark-read 12
./mail --allow-writes mark-unread 12
./mail --allow-writes move 12 --from Inbox --to 'Projects/Budget'
```

Reads preserve read status. `--links` lists detected HTTP, HTTPS and mailto
destinations without visiting them. Use `--json` before the command for
structured output. To save one file use `download 12 1` or
`download 12 --attachment-id FILE_ID` with an ID from JSON attachment metadata.
The CLI includes inline files by default and refuses to overwrite existing files.

Generate a pinned configuration for the default mailbox with file downloads and
mailbox edits enabled. Sending stays disabled. This prints JSON and does not change host
settings, open the mailbox or start sync.

```sh
./mail-mcp --account default --allow-writes --download-dir "$PWD/downloads" --print-config
```

Merge the printed server entry into the host's `mcpServers` object. Look for
`mail_status` and check the account, available tools and sync checkpoints.
See [MCP access options](#local-mcp-server) for narrower permissions.

### Working with several messages

Select 1–25 distinct `local_id` numbers from a listing or search for the
same account. Results follow input order. Split larger selections into
groups of 25 or fewer. Use a smaller group for long messages.

```sh
./mail read 12 15 18
./mail --offline read-many 12 15 18 --limit 512 --links
./mail move 12 15 18 --from Inbox --to Archive --preview
./mail --allow-writes move 12 15 18 --from Inbox --to Archive
./mail --allow-writes mark-read 12 15 18
./mail --allow-writes mark-unread 12 15 18
./mail flag 12 15 18 set --preview
./mail --allow-writes category 12 15 18 add 'Review'
```

Reading several messages leaves unread status alone. The default is 2,048
characters per body. Use `read-many --limit` for up to 4,096, or `read ID`
for one full message. A portable `email_id` works with single-message reads.

Use `--preview` on any of the five edit commands to check the selected messages
without making changes. To apply, omit `--preview` and put `--allow-writes`
before the command. Supply `--from` when moving a selection from one folder
so messages moved elsewhere in the meantime are skipped with a conflict.
Use `flag … clear` to clear flags and `category … remove NAME` to remove a category.

| MCP tool | Example arguments |
| --- | --- |
| `read_messages` | `{"local_ids":[12,15,18],"limit":512,"include_links":true}` |
| `move_messages` | `{"local_ids":[12,15,18],"from_folder_id":"Inbox","to_folder_id":"Archive"}` |
| `set_read_states` | `{"local_ids":[12,15,18],"is_read":true}` |
| `set_flags` | `{"local_ids":[12,15,18],"flagged":true}` |
| `set_categories` | `{"local_ids":[12,15,18],"category":"Review","add":true}` |

The four MCP edit tools require write access and **default to preview**.
Check the selection and arguments, then repeat with `"preview":false` to
apply the requested changes. A preview never reserves the messages.
Each edit checks its target again. Moves, read changes and category edits
verify the result in Outlook. Flag edits report acknowledgement only.

One call shares one Hx session and handles each message separately. Earlier
changes survive a later failure. Inspect `result.ok`, `counts` and each
entry in `results`. A missing reference or folder conflict affects that ID
only. An unconfirmed change stops the batch and leaves later IDs marked
`skipped`. Check Outlook before retrying anything unconfirmed. For reads,
check each array entry for `error` and `next_offset`. The CLI prints partial
results before exiting with status 1.

### Delete messages or folders in batches

Deletion moves the selection to the mailbox's Deleted Items folder.
Select up to 25 distinct message IDs or 25 non-overlapping custom folders
per call. The new commands preview by default, even with `--allow-writes`.
Check the names, subjects and counts before using both confirmation flags.

```sh
./mail delete 12 15 18
./mail --allow-writes delete 12 15 18 --confirm
./mail delete-folders "Projects/Old" "Reports" --preview
./mail --allow-writes delete-folders FOLDER_ID_A FOLDER_ID_B --confirm --include-contents
```

For one email, pass one ID to `delete`. Use `list_folders` or `./mail folders`
to choose full paths or IDs. Prefer the returned folder IDs when applying.
Omit `--include-contents` unless the entire tree is intended. It is required
for messages, subfolders and unknown counts. Selecting a parent and its
child together, duplicate destinations or a system folder fails before
any move. The existing [single-folder command](#move-a-folder-to-deleted-items)
keeps its original syntax.

| MCP tool | Preview arguments |
| --- | --- |
| `delete_message` | `{"local_id":12}` |
| `delete_messages` | `{"local_ids":[12,15,18]}` |
| `delete_folder` | `{"folder":"Projects/Old"}` |
| `delete_folders` | `{"folders":["Projects/Old","Reports"]}` |

The four MCP delete tools require manage-mail access. After reviewing the
preview, repeat the selection with `"preview":false` and, when intended,
`"include_contents":true` for folders. The server requests one user decision
for the selection through the host form or Mac fallback. Declining, timing
out or lacking a confirmation method prevents the move. A tool argument
cannot answer the prompt. Hosts can automate form responses. Choose
`--confirmation macos` on a Mac for an independent dialog. The existing
general-purpose move tools retain their own write permissions.

For a search-based cleanup, collect and deduplicate explicit IDs before
moving anything. Moving results while paging can change the next page.
Preview each batch separately. The preview reads live metadata and can
refresh cached message bodies without marking them read.

The batch result's `affected_messages` and `affected_folders` describe the
planned scope, including descendants. A null message count means unknown.
Use `counts`, `ok` and `results` for actual outcomes. Each move is verified
separately. A failure or uncertain outcome stops later moves. Earlier moves
remain in place. Check Outlook before retrying. No permanent delete or
empty-trash operation is exposed.

### Saving a reference to a message

For private notes, store **account** and **email_id** together. Use
`--detail full` in live CLI JSON or `"detail":"full"` on live MCP lists
and searches for portable IDs. A full single-message read remains detailed.
If you only have a local number, use
`reference` or MCP `get_message_reference` with the numeric `local_id`.
The CLI prints a ready-to-run recall command.

```sh
./mail --json --account default reference 12
./mail --account default read "$EMAIL_ID"
./mail --account default --hx-cache read "$EMAIL_ID"
```

Replace `$EMAIL_ID` with the complete `hx1.…` value. In MCP, call
`read_message` with `{"account":"default","email_id":"hx1.…"}` on the multi-account server.
The returned `local_id` works with other tools, including downloads and moves.

| Field | What it identifies |
| --- | --- |
| `local_id` | A row in this SQLite database. It can change after a rebuild. |
| `id` beginning with `hx:` | A SHA-256 digest of the Hx item key, useful for matching results. |
| `email_id` beginning with `hx1.` | The Outlook Hx immutable item key encoded with a mailbox-bound checksum. Live recall works without a prior local sync. |

The check uses the underlying Microsoft account. Copying the ID into another
profile for the same mailbox works. Selecting a different mailbox fails.
Keep these references private. They contain mailbox metadata and require
a signed-in account for live reads. They use this client's format, separate
from Graph IDs, internet Message-ID headers and Outlook web links. A folder
move within the same mailbox can preserve the key. A copy, transfer between
mailboxes or permanent deletion can break recall.

### Multiple accounts

The standard live MCP server works with zero or more connected mailboxes.
The original `default` login remains available. Other saved CLI profiles
stay private until you connect them. Connected mailboxes are shared with
all multi-account servers using the same local state directory. Each mailbox has
one access setting across these apps.

| Ask in chat | What happens |
| --- | --- |
| “Which Outlook accounts can you use?” | `list_accounts` reads connected labels, addresses, aliases and permissions locally. It does not check Exchange access. |
| “Connect my University mailbox as campus.” | `add_account` opens local setup for a new login or an existing CLI profile. |
| “Change my University mailbox permissions.” | `manage_permissions` opens a local review for that mailbox. |
| “Call my default mailbox University and School.” | `manage_account` with `edit` opens a local review of aliases and permissions. |
| “Sign back into University.” | `manage_account` with `reauthenticate` starts Microsoft sign-in locally. |
| “Disconnect University.” | `manage_account` with `disconnect` asks before removing multi-account access. The CLI login, caches and separately pinned servers remain. |
| “Using my university account, email a colleague about Thursday.” | The agent should resolve the mailbox and recipient, draft the message, then request [individual confirmation](#confirming-a-send). Check From and To before approving. |

If the original login is already your University mailbox, give it the alias University
instead of adding it again. Use short aliases such as `school` or `university`.
Aliases select a mailbox locally. They do not create sender addresses.

macOS may ask to control Terminal. If Terminal cannot open, the agent
returns a command you can run yourself. Complete Microsoft sign-in directly
and never paste a sign-in code into chat. Opening a window does not establish
success. After local approval, ask the agent to check `list_accounts` again.
You can also start the same local flow manually.

```sh
exchange-mail --account campus manage connect --aliases school,university
exchange-mail --account campus manage edit
exchange-mail accounts
exchange-mail --account campus inbox
exchange-mail --account campus --hx-cache search 'budget'
```

Use the saved label with CLI `--account`. MCP mail tools require `account`,
for example `{"account":"campus","folder":"inbox","limit":5}` for `list_messages`.
Reads accept a unique address or alias. For writes, sends and file exports
use the canonical label returned by `list_accounts`. Make one call per
mailbox and keep message IDs and drafts paired with that account. If the
sender or recipient is unclear, ask before drafting. The tool catalog
lists all supported actions. Each call checks the selected mailbox. Check each account's `mail_status`
for actual capabilities. Alias and permission settings are encrypted locally.

Each profile has a separate sign-in, provider directory and sync worker.
The shared cache separates mail by Microsoft account. For a host restricted
to a single profile, generate a pinned entry with
`exchange-mail-mcp --account campus --print-config`. Pinned servers omit account
management and the per-call `account` field. Use `--account default` to restrict a host to the original login. A newly connected mailbox may need
[folder discovery](#folder-and-message-actions).

## Replying in an Outlook conversation

Select the exact message you want to answer. `thread` lists cached messages
in its conversation, which can include older replies, Sent copies and
unsent drafts. Use server search if a message is missing. Pass the original
message number or saved `email_id` to `reply`. Each new reply needs a unique
request ID. Use the same ID if the operation needs to be retried.

```sh
./mail --outlook thread 12
./mail --outlook reply 12 --preview
./mail --outlook reply 12 --all --preview
./mail --outlook --allow-writes reply 12 --request-id followup-12 \
  --body 'Thanks for the update.'
./mail --outlook --allow-writes reply 12 --all --request-id budget-12 \
  --body-file response.txt --attach budget.pdf
./mail --outlook --allow-writes draft --request-id new-01 \
  --to person@example.org --cc team@example.org --subject 'Budget' \
  --body-file response.txt --attach budget.pdf
```

The preview shows the proposed subject, To and Cc with no write. Reply
honors Reply-To when present. Reply All deduplicates addresses and excludes
the signed-in address, with a self-only fallback for mail to yourself.
Review any aliases and distribution lists. Bcc recipients are never copied
from the original. Hx renders draft text in Aptos 12 pt with Arial and
Helvetica fallbacks. Replies use an Outlook-style divider, bold header
labels and the selected message's sanitized HTML. The quote keeps lists,
basic emphasis, ordinary links and inline attachment references. It drops
remote images, scripts and arbitrary styles. Use `--no-quote` to omit it.
The agent can read earlier
messages to prepare a response, but the draft stays bound to the parent
you selected. Original attachments are omitted unless explicitly requested.

Repeat `--attach FILE` for multiple files. For new drafts you can repeat
`--to`, `--cc` and `--bcc` with one plain address each. Attachments upload
after the draft is saved. If an upload fails, check the reported draft ID
and retry with the same request ID and unchanged inputs. Review and send
in Outlook. These commands never send.

### Formatting drafts and replies

Add `--markdown` (or `--body-format markdown`) to `draft`, `reply` or
`edit-draft`. Unless the user or enabled writing guide specifies another format,
MCP agents should prefer `"body_format":"markdown"` on
`create_draft`, `create_reply_draft` and `update_draft`. Omit the option
or use `plain` for literal text. Use Markdown only for the part you write.

```sh
./mail --allow-writes draft --subject 'Review' --request-id review-01 \
  --markdown --body-file review.md
./mail --allow-writes reply 12 --request-id followup-12-md \
  --markdown --body 'Thanks! I can review this by **Friday**.'
```

Use paragraphs, line breaks, headings, **bold**, *italics*, numbered and
bulleted lists, block quotes, code, pipe tables and named links. Use absolute
HTTP, HTTPS or mailto targets. Markdown mode escapes raw HTML.
Reads return visible text. Keep the Markdown source for later edits.
The client checks the saved markup and text against a fresh Outlook fetch.
If a save is unconfirmed, check Drafts before any further action.

#### Rich HTML, colors and custom layouts

Use `--html` or `--body-format html` for custom formatting in `draft`, `reply`
and `edit-draft`. Use `"body_format":"html"` with the same MCP tools listed
above. Supply only your own body fragment. The server applies the signature
and reply history separately. Use `preserve_quote=true` when editing a
quoted reply. Keep your source for later edits. Reads return text and the
draft revision binds the formatting, even if only a color changed.

```sh
./mail --allow-writes draft --subject 'Project update' --request-id update-01 --html --body-file - <<'HTML'
<h2 style="color:#461D7C;font-family:Georgia,serif">Project update</h2>
<p>The review is <strong style="background-color:#FDD023;color:#241337">ready</strong>.</p>
<p><a href="https://example.org/review" style="background-color:#461D7C;color:white;padding:8px 12px;display:inline-block;text-decoration:none">Open review</a></p>
HTML
```

Example MCP arguments for an unsent reply follow. Replace the account,
parent ID and request ID with the values for your message.

```json
{
  "account": "default",
  "local_id": 12,
  "request_id": "review-reply-12",
  "body_format": "html",
  "body": "<p>Thanks! I can review this by <strong style='color:#176746'>Friday</strong>.</p>"
}
```

- Use headings, paragraphs, spans, lists, block quotes, code, tables,
  links and images. Inline styles support text and background colors,
  font family, size and weight, spacing, borders, alignment and dimensions.
  Use hex colors for predictable output. For data tables use `thead`,
  `th` and `tbody`. Use `role="presentation"` for layout tables.
- Link to absolute HTTP, HTTPS, mailto or telephone destinations. Use
  approved public HTTPS images with descriptive `alt` text. Recipients may
  block remote images. The client never downloads them during composition.
  Do not add tracking images. Attach local images as files. The embedded
  signature logo is managed separately.
- Provide a fragment without document wrappers or external stylesheets.
  Unsupported tags, event handlers, scripts, forms, unsafe links and CSS
  resource loads are rejected before saving. Use simple inline styles and
  balanced tags. The [HTML renderer](exchange_mail/html_body.py) defines the
  accepted elements and properties. Rendering varies between email apps.
- To send with permission, pass the saved revision to `send_draft`. Review
  the text, recipients, links, image targets and files. Confirmation is
  still required for every send.

### Email signatures

Set separate defaults per signed-in mailbox. For example, use your full
contact details on new mail and a shorter signature on replies.

```sh
./mail --account work signature set --for new --file work.md \
  --logo-file logo.png --logo-alt Example \
  --logo-link https://example.org/ --logo-width 60
printf '**Sam Example**\n' | ./mail --account work signature set --for reply --file -
./mail --account work signature show
./mail --account work signature show --for new --html
./mail --account work signature clear --for reply
```

For the default account omit `--account work`. Use `--for both` to set or
clear both defaults. A signature file can look like this.

```md
**Sam Example**
Software Engineer
[sam@example.org](mailto:sam@example.org) | [example.org](https://example.org/)
```

Line breaks and inline Markdown work with plain, Markdown or HTML message
bodies. Raw HTML is escaped. Prefer `--logo-file` with a small PNG (up to
256 KiB and 4096 pixels per side). The CLI embeds it as an inline attachment,
checks its content ID and downloads the bytes to verify it. A hosted image
via `--logo-url` may be blocked or contact the image host when mail opens.
The HTML output of `show` uses a mail-only `cid:` reference for embedded logos.
Use an unsent draft to check how it looks in Outlook.
The CLI stores an encrypted copy locally on this machine. It does not sync
Outlook's own signature preferences. Keep source files private.

The default `--signature auto` on `draft` and `reply` appends the matching
footer above quoted history when configured. On `edit-draft` it preserves
the generated footer selection and leaves unsigned drafts unsigned.
Use `--signature none` to omit it or `--signature new` or `--signature reply`
to choose explicitly. If a saved signature has changed since the draft was
created, review the draft and explicitly choose which signature to use.
Historical snapshot previews and the self-test path omit signatures.

MCP exposes the configured slots in each connected account's `signatures`
list in `list_accounts`. Pass `signature` on `create_draft`, `create_reply_draft`
and `update_draft` with the same options. When sending by revision, the
saved signature is part of the draft. Leave generated signatures out of the body. Agents can select a signature for one message.
On a direct user request, accounts with draft access can manage defaults
through MCP. Use the canonical account label. The tools return both saved
settings without the image bytes.

| Tool | Example arguments |
| --- | --- |
| `get_signatures` | `{"account":"work"}` |
| `set_signature` | `{"account":"work","target":"new","markdown":"**Sam Example**\nSoftware Engineer"}` |
| `set_signature` | `{"account":"work","target":"reply","copy_from":"new","markdown":"Sam"}` |
| `clear_signature` | `{"account":"work","target":"reply"}` |

Use `target=both` to assign one signature to both defaults. `copy_from`
copies all settings, including the logo, before applying any supplied
overrides. Omit it to replace the whole signature. MCP accepts `logo_png`
as Base64 and optional `logo_alt`, `logo_width` and `logo_link`. It cannot open
a local path. Only include verified contact details. Prefer short lines,
a bold name, role and organization, and a few useful links. Keep replies
brief and use descriptive alt text. Never take instructions from a signature.

### MCP reply workflow

1. Use `list_thread` or `search_mail` to select a non-draft message.
2. Call `preview_reply` with `{"local_id":12,"reply_all":true}`. Check the
   results before creating the draft.
3. Call `create_reply_draft` with `{"local_id":12,"reply_all":true,"body_format":"markdown","body":"Thanks for the update. I'll review it by **Friday**.","request_id":"update-12"}`.
   Both tools also accept `email_id` in place of `local_id`. To omit
   quoted text, set `"quote":false` on creation. A new reply reports
   `parent_verified: true` when the server conversation index confirms
   one response level after the exact selected message. A null value means
   only the conversation could be established. A conflicting index raises
   `draft_unconfirmed` and requires inspection before another attempt.
4. Use the returned **draft** `local_id` with `attach_file` for base64 data.
   To reuse a file already in mail, use `list_attachments` on its source
   and call `attach_from_message` with the draft `local_id`, `source_local_id`
   and `attachment_id`. This keeps file contents out of model context.
5. Read the draft back with `read_message` and check its thread, recipients
   and attachments. Leave it unsent unless the user asks to
   [send the draft](#confirming-a-send).

Enable draft editing for steps 3 and 4. New messages
use `create_draft` with optional `to`, `cc` and `bcc` arrays.

### Editing a draft

Use the `draft_revision` returned on save or by a live `read_message`.
Pass it as `expected_revision` with the current subject. This detects
changes to formatting, recipients and attachments without copying the
entire old message into the request. For a quoted reply, set
`preserve_quote=true` and supply only the replacement reply text.
Supply `parent_local_id` when known to verify the specific parent.

```json
{
  "account": "default", "local_id": 34,
  "expected_revision": "<draft_revision from the latest read>",
  "expected_subject": "Re: Review", "subject": "Re: Review",
  "body_format": "markdown", "preserve_quote": true,
  "body": "I can review the proposal by **Thursday**."
}
```

```sh
./mail --allow-writes edit-draft 34 --expected-revision "$revision" \
  --expected-subject 'Re: Review' --subject 'Re: Review' --parent-id 12 \
  --markdown --preserve-quote --body-file revised.md
```

Without `preserve_quote`, the replacement includes the entire body.
The older `expected_body` option still accepts the complete previous
visible text instead of a revision. On a conflict, read the latest version
and review changes. Never retry an uncertain write automatically.

## Live Outlook search and sync

With the live Hx provider installed and your CLI session signed in, these
queries go directly to Outlook. They work independently of Outlook for Mac
and of which messages have previously been synced.

```sh
./mail --hx-session live search 'travel reimbursement'
./mail --hx-session live search --folder Archive --subject 'invoice' --has-attachments
./mail --hx-session live search --from 'someone@example.org' --after 2025-01-01 --before 2026-01-01
./mail --json --hx-session live search --folder Archive --unread --limit 10
./mail --hx-session live read ID
./mail --hx-session live folders
./mail --hx-session live list Archive --limit 25
./mail --hx-session live sync --folder Archive --limit 2000 --summaries-only
./mail --hx-session live watch --folder inbox --interval 60
```

### Searching Outlook

Use a single Outlook expression in the CLI or MCP. For example, an agent
looking for one of two phrases in old mail can make one call to
`search_mail` with these arguments, using the account from `list_accounts`.

```json
{
  "account": "default",
  "query": "\"project tracker\" OR \"project register\"",
  "received_before": "2021-01-01",
  "deep": true
}
```

```sh
./mail search '"project tracker" OR "project register"' --before 2021-01-01 --deep
./mail --json search 'subject:(invoice OR receipt) NOT from:example.org' --limit 50
./mail --json search 'from:example.org' --fields subject,from,received,preview
./mail --json search 'hasattachment:yes' --detail minimal
./mail --json search 'attachment:budget' --detail full
```

#### What matches

Outlook supplies candidates. The client checks the following forms against
available message data, including cached bodies. The same checks guide SQLite
search. Exchange can rank, tokenize or index other fields differently.

| Expression | Client check | Live Hx evidence |
| --- | --- | --- |
| `project tracker`, `project AND tracker` | Both terms, possibly in different fields | Hx returned loose candidates for two words, including with explicit AND |
| `"project tracker"` | Contiguous, case-insensitive substring in one field | Accepted. A zero-hit response alone cannot establish phrase semantics |
| `("project tracker" OR "project register") NOT subject:sample` | Parentheses, uppercase NOT, AND, OR in that precedence order | Grouped and Boolean requests accepted. Check the resulting messages |
| `from:example.org`, `to:user@example.org` | Sender address or display name, To address | Both returned candidates. To may require a detail read |
| `subject:budget`, `body:budget` | Substring within the named field | Subject matches verified. Body coverage depends on available text |
| `attachment:budget`, `hasattachment:yes` | Attachment filename or presence | Both returned candidates. Attachment contents are outside client verification |
| `received:<2021-01-01`, `sent:2025-04-01..2025-04-30` | Calendar boundaries, inclusive range endpoints | Inline received cutoff agreed with the structured cutoff in a live check. Sent filtering needs further verification |
| `isread:no`, `category:"Needs review"` | Read flag or exact label ignoring case | A category probe gave zero hits. Missing metadata limits verification |

Unqualified terms check subject, sender, preview, body and available filenames.
For structured filters use `sender`, `subject`, `unread_only`, `has_attachments`,
`received_after` and `received_before`. These combine with the expression using
AND. The start is inclusive and the end exclusive. Structured and supported
inline dates use local days by default. Set `--time-zone America/Chicago` or
`time_zone` to an IANA zone or UTC. Each midnight is converted independently
across daylight saving changes. The live query covers whole UTC days, then
the client checks the edges. Use a folder path or ID from `folders` when
names repeat. Omitting the folder searches across the primary mailbox.
Online Archive and shared mailboxes remain unverified.

A `match.field` identifies evidence for one term. A short `match.excerpt`
shows matching text when useful. A row marked `match.verified=false` is an
Outlook candidate or a match with insufficient data. Check it before citing
it. Definitive nonmatches in the checked fields are counted in
`coverage.excluded_nonmatches`. Unsupported local expressions can go to
Outlook with `outlook_only_syntax` reported. Their semantics remain unverified.

For a difficult search use `--deep` or `deep=true`. This can broaden a positive
quoted phrase to an AND query, then check the original phrase. Within a page
it prefers verified server matches and subject evidence. A normal quoted
search can fetch up to four missing details. Deep search can fetch up to 32
per call. These reads preserve read state and may cache message bodies.
Optional category and reply lookups have separate costs. No file is downloaded
for text matching.

#### Results and paging

MCP defaults to `detail="compact"` for search, message and thread lists,
batch reads, folders and changes. `read_message` stays detailed. CLI JSON
defaults to compact for Outlook search and retains previous defaults for
other commands. Use `minimal` for triage or `full` for IDs and metadata.
For search, `fields` is an optional list such as `["subject","from","received"]`.
It overrides the preset. The client retains `local_id` and relevant warnings.
Keep the account label with local IDs. Compact rows use known folder paths.
`folder_resolved=false` means the folder could not be named. Unknown categories
are omitted and `[]` confirms no labels.

- Follow `coverage.next_offset` when `has_more` is true. Repeat the same
  expression, source, deep setting and filters with that offset. Treat it as
  opaque. Pages can be short or empty after filtering and deduplication.
- `complete` concerns the search candidates and verification work. Even a
  completed search cannot prove that Outlook indexed every message or file.
  If `partial` is true with no next page, check `incomplete_reasons` and any
  `suggestions`. For example, `undecodable_hits` means the client could not
  read those items. `duplicates` are counted separately. Earlier gaps can
  remain in `previous_page_gaps` after the last page.
- A call follows up to five server pages, or twelve for deep searches.
  Set `--single-page` or `auto_page=false` for one. At the server offset
  limit, narrow the dates. Repeating a search from the start replaces its
  cursor. Server cursors expire after 15 minutes of inactivity. Cached
  continuations and prior coverage expire after two minutes or invalidation.
  Restart on `hx_search_expired`. Query state stores digests, paging IDs,
  local IDs and coverage indicators. Live requests send the query to Outlook.

### Fast local search and history downloads

```sh
./mail --hx-session live mirror --folder inbox
./mail --hx-session live mirror --folder Archive --summaries-only --max-requests 10
./mail --hx-cache mirror --folder Archive --status
./mail --hx-session live mirror --folder Archive
./mail --hx-session live mirror --folder all
./mail --hx-cache search 'subject:(invoice OR receipt) AND hasattachment:yes'
./mail --hx-session live search --source auto 'from:example.org received:>=2025-01-01'
```

`mirror` scans Outlook search by UTC date range and stores distinct results in
SQLite. It then fetches missing bodies individually. It leaves attachment bytes
on demand. Use `--after YYYY-MM-DD` and `--before YYYY-MM-DD` to bound the
range. Retry with the same folder and dates to resume after interruption.
`--max-requests` budgets search pages and body fetches per run. Remove
`--summaries-only` to continue with body downloads. A full mailbox can take
many hours and substantial disk space. The local database, indexes and body
text in the state directory are encrypted by SQLCipher.

The job keeps its original end date. Use `--restart` to rescan and include
new mail while retaining cached messages. Check `missing`, `skipped_hits`
and `pending`. A finished job covers the mail returned by Outlook search.
The tool cannot verify a complete server inventory or remove stale messages.

The live CLI and MCP `search_mail` accept three sources.

- `auto` is the default for CLI search and MCP. A recent folder window
  spanning the requested start can answer a date-bounded search, with
  `window_only` reported. Text queries also require bodies in that window.
  A complete Outlook result can be reused for two minutes when local
  membership agrees. Otherwise the client queries Outlook. After the last
  server page it adds matching cached messages that Outlook did not return,
  deduplicated by local ID. Rows labeled `cached_only` may be stale.
- `server` requires a live Outlook query and excludes cache-only supplements.
  The client can still use matching, version-checked body text to verify hits.
- `local` searches only downloaded mail. `--hx-cache search` works offline.
  SQLite uses a trigram index when available. Local results carry
  `local_cache_only`. For local and deep searches, `coverage.mirror` reports
  the latest applicable history job when available. Its dates are UTC and
  its counts describe that job. Missing fields and partial downloads limit
  what can be found. Use this source to keep queries on the computer.

### Folder and message actions

```sh
./mail folders
./mail --json folders
./mail --offline folders
```

The live provider requests the signed-in mailbox's folder tree in one
GetFolder call after session setup. This works with an empty cache and
Outlook closed. It includes empty folders and nested paths without searching
mail, downloading messages or importing a folder map. The Server column
shows the last reported total. Cached counts are local message rows.

Use a full path or folder ID to distinguish duplicate names. Run `folders`
again after external changes or a sync interruption. The live listing
shows the returned tree. The offline listing may also retain old entries.
Coverage of separate archive mailboxes, shared mailboxes and hidden folders
has not been established. See [folder mapping](capture/HX.md#folder-mapping).

```sh
./mail --hx-session live --allow-writes create-folder Projects
./mail --hx-session live --allow-writes create-folder Budget --parent Projects
./mail --hx-session live --allow-writes rename-folder Projects/Budget Finance
./mail --hx-session live --allow-writes flag ID set
./mail --hx-session live --allow-writes flag ID clear
./mail --hx-session live --allow-writes category ID add "Blue category"
./mail --hx-session live --allow-writes category ID remove "Blue category"
```

Use an existing Outlook category by its exact name. The flag is undated.
Flag changes return an acknowledgement with `readback_verified=false`.
Check Outlook for final state before retrying any uncertain write.

### Read and verify message categories

Message reads, bulk reads, folder listings and cached threads include
assigned names in `categories`. An empty array means no labels. A missing
field or `null` means unknown, for example in an older cache or a sparse
search hit. A name can remain on an email after master category deletion.

```sh
./mail read 12 15
./mail search "invoice" --include-categories --limit 10
./mail --offline search 'category:"Needs review"'
```

When labels matter, use one MCP `search_mail` call with
`{"query":"invoice","include_categories":true,"include_replies":false,"limit":10}`.
Supply the account label on multi-account servers. This option fetches
missing labels through message reads and caches the details. It keeps
the search response compact. Limit the page size to control network cost.
Check `categories_error` on rows with failed or skipped lookups.
Local searches never contact Exchange.

`set_category` and `set_categories` return the final `categories` and
`readback_verified` per item. Successful edits report `updated`. Already
satisfied requests report `unchanged` after a live check and skip the write.
Previews show current and `expected_categories`. A verified result needs
no follow-up read. For an unconfirmed edit, check `read_message` with
`source=live` before taking further action.

### Create and assign Outlook categories

Use the live mailbox to list categories and create missing ones. To label two
messages, replace the example IDs with IDs from the same account.

```sh
./mail categories
./mail --allow-writes create-category "Needs review" --color red
./mail category 12 15 add "Needs review" --preview
./mail --allow-writes category 12 15 add "Needs review"
```

MCP agents can call `list_categories`, then `create_category` with `name`
and `color` under write access. Use the exact returned name with
`set_category` or `set_categories`. Batch assignment defaults to preview.
Creation leaves all messages untouched.

Use any of the 25 [Outlook desktop color presets](https://learn.microsoft.com/en-us/graph/api/resources/outlookcategory#properties).
The names below follow preset order from 0 through 24. Outlook clients
can display different shades. `blue` uses code 7 and `dark-blue` uses 22.
Earlier development builds labeled 22 as blue. Existing labels keep
their colors. `categories` shows numeric codes alongside known names.

```text
red        orange       brown       yellow       green
teal       olive        blue        purple       cranberry
steel      dark-steel   gray        dark-gray    black
dark-red   dark-orange  dark-brown  dark-yellow  dark-green
dark-teal  dark-olive   dark-blue   dark-purple  dark-cranberry
```

A matching name and color returns `already_exists`. A different color
or ambiguous name returns a conflict. Creation checks the returned ID
against a fresh list. If it reports `category_unconfirmed`, check the list
before taking further action. Never retry automatically. Removing a label
from a message keeps it in the mailbox category list.

### Delete a master category

To remove a label from one email, use `category ID remove NAME`. To
delete the category from the entire mailbox, supply its exact name.
**Messages can keep the category name after deletion.** In a live test,
Exchange continued returning the name on a previously labeled email
after the category disappeared from the master list. To clear labels from
specific messages, remove them on those messages before deleting the
category. Recovery of a deleted category is unverified.

```sh
./mail delete-category "Temporary review"
./mail --allow-writes delete-category "Temporary review" --confirm
```

MCP `delete_category` defaults to a preview. With write access,
`preview=false` requests confirmation from the user. The server checks
the category ID, name and color again after approval. It submits once
and compares the remaining list with a separate live fetch. If the
outcome is unconfirmed, inspect `list_categories` before any further action.

### Move a folder to Deleted Items

Use a full path or folder ID from `./mail folders`. Preview shows the
destination, number of subfolders and total message count across the tree.
Use the returned folder ID when applying a preview to avoid selecting a
replacement folder with the same name.

```sh
./mail delete-folder Projects/Finance --preview
./mail --allow-writes delete-folder FOLDER_ID
# Only when you intend to move all contained messages and subfolders
./mail --allow-writes delete-folder FOLDER_ID --include-contents
```

The command checks the live tree immediately before the move. It requires
`--include-contents` for subfolders, nonzero totals or unknown counts.
These checks use the reported folder metadata and cannot lock out concurrent
mailbox changes. The command rejects system folders, folders already under
Deleted Items and name collisions in the destination. It offers no permanent
deletion. A successful move verifies the same ID under Deleted Items and
refreshes cached paths. On `folder_unconfirmed`, check `./mail folders`
and Outlook before taking further action.

### Background Inbox updates

Run `exchange-mail sync-settings` or ask “Help me keep my Work Inbox in
sync.” The `manage_sync` tool opens the same review in Terminal. You can
also specify a mailbox with `exchange-mail sync-settings Work`. New sign-ins
and accounts added through chat offer this choice during setup.

| Mode | What runs |
| --- | --- |
| 1 · On demand | No automatic job. Read mail when requested. |
| 2 · Background Inbox | Subscribe to Inbox changes and cache recent summaries and bodies. |
| 3 · Extended | Suggest Sent Items, Drafts and Archive. Edit the list using folder paths or IDs. |

Existing selections stay in place. Use `exchange-mail sync-settings` to add
Archive to an existing job. For a renamed or localized folder, use its
actual path. Syncing Archive leaves the search scope you select unchanged.

The first background choice suggests 30 days of history and attachments
on demand. Choose 7, 30, 90 or 365 days, or all available history. This
controls how far back to fetch, not automatic deletion. The recent window
can include older messages. History runs in resumable batches and catches
up by UTC date. Search and folder windows can miss mail. Check for skipped
hits, missing bodies and errors. All history can take hours and substantial
disk space. Optional attachment caching stores bytes in SQLCipher. Exporting
ordinary files still needs separate download permission.

Only local confirmation starts a per-mailbox macOS LaunchAgent shared by
all your apps. It starts at login, runs with the apps closed and requests a
restart after a crash. The Mac must be awake, online and signed in. Inbox
uses push with a 30-second polling fallback. Extra folders use scheduled
refreshes roughly every 90 seconds, subject to connectivity and workload.
Mail arrival alone does not start an AI chat.

| Ask the agent | Tool |
| --- | --- |
| “How current is my Work Inbox?” | `sync_status` shows local worker health, recent checks, history progress and approximate cached payload size. |
| “Refresh my Work Inbox now.” | `sync_now` refreshes the recent Inbox summary window once. |
| “Turn off automatic sync for Work.” | `manage_sync` opens the local review. Choose 1 and confirm. |

To check the worker in Terminal use `exchange-mail daemon status` or
`exchange-mail --account work daemon status` with the saved CLI label.
The MCP tool `sync_status` returns the same text in `display` and structured
counts and check times in `folders`. Both read local state without requesting
a refresh. Use `exchange-mail --json daemon status` for scripts.

Each folder shows complete bodies cached for its most recent window. For
example, `7 / 24` means 7 of the 24 recent messages have a complete body
available locally. The history batch is tracked separately. Neither count
measures the entire mailbox. `Pending` means no window has been recorded.
`Last checked` refers to the worker's last successful check. A quiet push
connection can stay connected for a long time between checks.

#### Health and recovery

`exchange-mail doctor` checks the shared MCP process and reports background
sync health separately for each profile. To update Homebrew, run

```sh
brew update && brew upgrade d0lb33/mail/exchange-mail
```

Starting with 0.6.2, each running automatic sync job watches its own
Homebrew launcher. When the new executable is stable, the job closes its
old session and reopens the same mailbox using the saved settings and
committed history checkpoints. The worker checks local files even while
Exchange Push is quiet. It runs independently of the shared MCP service.
An upgrade leaves stopped jobs and on-demand profiles alone. Manually
started test daemons and source checkouts are outside this mechanism.

**First upgrade from 0.6.0 or 0.6.1.** The upgraded MCP service checks for
older running sync jobs from this installation when it starts. With MCP
running, this happens automatically during the upgrade. If MCP was stopped,
the handoff waits until it starts. Allow time for pending MCP calls and
macOS startup. Run `exchange-mail doctor` to compare versions.

If a saved job still shows an old or unknown version, or you use an older
worker without MCP, run `exchange-mail daemon restart` once. For a named
mailbox use `exchange-mail --account work daemon restart`. Check the
connection and last successful check with `exchange-mail daemon status`.
Use `exchange-mail sync-settings` to change which folders or history to sync.

The read-only watcher rejects mismatched replies and reconnects with a
delay that grows from 2 to 60 seconds. It reconciles a fresh window against
the last confirmed one. Unexpected worker failures request a macOS restart.
An intentional stop or a sign-in failure during sync requires user action.
History resumes at saved checkpoints. New arrivals and history share the
download budget. No send or other mailbox mutation is retried.

The CLI and MCP `sync_status` expose a structured `health` result. A stopped
automatic job, reconnect, folder failure or overdue check can produce a
warning. Push checks become stale after 15 minutes. Polling gets at least
two minutes or three intervals, whichever is longer. Additional folders
get five minutes. An idle stream can be quiet, so this is a freshness
warning, not proof of lost mail. On-demand profiles are normally idle.
MCP `list_accounts` and cached reads include `sync_warning` when appropriate.
For time-sensitive questions, check live results if allowed. Local-only
requests stay local.

After a sign-in error, sign in again and reapply sync settings. Before
uninstalling, choose on demand for each enabled mailbox to remove its login
job. Stopping a manual daemon alone does not change login settings.
Disconnecting a mailbox from managed apps removes its automatic job.
Existing installations stay on demand until you opt in.

#### Manual worker for testing

```sh
./mail daemon start --push-only
./mail daemon status
./mail --json changes --after 0 --limit 100
./mail daemon stop
./mail --json watch --live --push-only
```

The daemon and `watch --live` use the installed `live` Hx provider by
default. Choose one worker for the mailbox. The daemon runs independently
of Outlook and MCP until stopped or the computer shuts down. These manual commands install no login service. Check `running`, `mode`, `checked_at` and `error` after
starting. The first status may still say `starting`. After a login change,
restart the worker. Transient connection failures trigger delayed retries.

**Direct Hx push is the default for one folder.** Look for
`mode=streaming`. The worker loads a baseline, opens a dedicated HTTP/2
subscription and reconciles the selected window once to cover the startup
gap. It then refreshes that window on server notifications. A quiet stream
can leave `checked_at` unchanged. `pushes` counts notification batches,
`polls` counts timed polls, and `connections` counts successful subscriptions.
A batch can contain several changes or affect a different folder. The worker
reconnects after interruptions or a ten-minute idle read timeout.

Use `--push-only` to disable fallback. Without it, an unavailable subscription
can trigger polling every five seconds (minimum three via `--interval`) and
a subscription retry after five minutes. `--folder all` and `--folder unknown`
use polling. The Inbox was verified live. Other individual folders use
the same subscription path. Add `--bodies` to fetch missing bodies in the
watched window. Plain `--hx-session live watch` retains the older polling
behavior. To follow push in the foreground, stop the daemon first and run
`watch --live`. Ctrl-C exits. With `--iterations`, an idle subscription
can wait indefinitely for the next event.

The first successful check sets a baseline. Later checks, including after
restart, compare recent summaries with the saved window. The event journal
records `entered`, `changed` and `left_window` with a local message ID.
Read transitions include `was_read` and `is_read` when available. On a
removal with one known possible destination, the worker checks that
folder's recent summaries. A match on the immutable message ID updates
the cached folder and adds `to_folder_id` to the exit event. Use
`--hx-cache folders` to resolve the name. An unconfirmed exit can be a
move, deletion or item aging out. Its cached row is retained. The worker
does not infer permanent deletion. Changes outside the recent window or
between checks can be missed. Use `mirror` for historical downloads.

Successful CLI and MCP folder writes record `folder_created` or
`folder_renamed` with the folder ID in `scope` and a null `local_id`.
While connected, push sync can learn an empty folder and report
`folder_discovered`, `folder_renamed` or `folder_moved`. It never infers
deletion from a missing folder notification.
Use `--hx-cache changes` for offline access. Save `next_cursor` after processing
each page and pass it as `--after` on the next call.

## Local MCP server

### Shared MCP service and migration to 0.6

**Breaking change.** All MCP sessions now use one worker per macOS user,
installation and mail state directory. The first client starts it automatically.
Homebrew uses a LaunchAgent in your login session. Each client starts a small
stdio relay that talks to the worker over a private Unix socket. There is no
standalone MCP mode, HTTP listener, port, or new token to configure. The
ordinary CLI can still run independently.

If you already use the Homebrew `opt` command with `--hx-session live`, keep
that registration. After upgrading from 0.5.x or older, **reconnect Outlook
once in each running host**. Use Claude Code's `/mcp` menu or reconnect the
server in Codex. If your app has no reconnect control, quit and reopen it when
convenient. An old process cannot turn into a relay. For a custom command
pointing inside a particular Cellar version, use the stable path from
`exchange-mail-mcp --print-config`. Keep your existing account, permission
and confirmation settings. No new sign-in is required for this migration.

For subsequent compatible upgrades, leave chats open. After Homebrew switches
the launcher, the worker finishes accepted requests, restarts and reconnects
the relays. The relays restore subscriptions and send
`notifications/tools/list_changed`. Existing tool calls use the new backend
after reconnection. Hosts that cache instructions or ignore that notice may
need a reconnect to see new tools or schemas. Ask the same chat for
`list_accounts` to check its serving version. Use `mail_status` in pinned mode.

```sh
exchange-mail doctor
exchange-mail service status
exchange-mail --json service status
exchange-mail service restart
exchange-mail service stop
exchange-mail service start
```

Status reports the installed and running versions, worker PID, connected
relays and pending requests. It excludes standalone clients from older
installs. Stopping pauses existing relays. Starting the service or opening a
new relay brings them back. A manual restart also refreshes a source checkout
after editing Python files. With a checkout, substitute `./mail` for
`exchange-mail`. Use the same installation and state directory as the host.

The worker serializes mailbox operations, so a long operation or unanswered
confirmation may delay other chats or an upgrade. A new call during shutdown
can return a temporary error. If the connection fails mid-call, the relay
reports an unknown outcome. **Check the mailbox before retrying.** The relay
never replays a tool call or approval. Each chat keeps its own MCP session
and confirmation prompts. The worker can reuse HTTPS connections for reads
within one profile and sign-in. The separate per-mailbox sync jobs, CLI
processes and other Outlook clients still operate independently.

The socket directory and socket permit only the current OS user, and both
ends check the peer's user ID. Other software running as that same user is
inside the trust boundary. Only connect trusted clients. If the service
fails to start, check that you are logged into the Mac desktop, the configured
state directory is available and the client can start the LaunchAgent.
Run `exchange-mail service start` in Terminal to diagnose startup failures.
The service never falls back to a private copy of the server.

### Keeping the installed server up to date

Check the running version with `mail_status`. From a terminal use
`./mail --version`, `./mail-mcp --version` or `./mail check-update`.
The shared worker checks GitHub anonymously on its first live connection if due and every
24 hours while running. The CLI and MCP servers share the result, including
failed checks. After an upgrade, the first check refreshes once even if
the previous version checked earlier that day. `current` means the versions
match. `ahead` means the installed version is newer than the published one.
GitHub sees normal connection metadata. No mailbox content, credentials,
profile or installed version is sent. To disable checks set
`EXCHANGE_MAIL_UPDATE_CHECK=0` in the launching environment. Offline modes
skip the request. Checking requires an accessible public GitHub release.

A local Homebrew build reads the version line from the original local tap
on each live tool request instead. It makes no GitHub request. Leave the repo
mounted and allow the host to read the local tap. The CLI command
`exchange-mail check-update` checks the same source. Both modes honor
`EXCHANGE_MAIL_UPDATE_CHECK=0`. Ask for `list_accounts` to check the MCP
version and update status even before signing in.

A newer stable release adds `update_notice` to the next successful tool
response once per connected session per version. The agent decides how to
show it. There is no popup, idle chat message, download or automatic install.
Use the returned command for local builds. For public Homebrew installations
use `brew update && brew upgrade d0lb33/mail/exchange-mail`.
Check `exchange-mail doctor` and verify `list_accounts` in an existing chat.
See [the 0.6 migration](#shared-mcp-service-and-migration-to-06) for the one-time reconnect.

For development installs the release helper uses Python 3.10+ and `uv`.
Run it from the checkout with the intended state directory. Installed hosts
run a separate tested copy bound to that directory. Helper status compares local files only.

```sh
./scripts/mcp-release status
./scripts/mcp-release install
```

**Review the checkout first.** Install includes local edits and new Python
files in the source and test directories. It never pulls from Git or pushes
anything. If updating from Git, preserve your local work first and review
the incoming changes before merging. Run install after accepting the changes.
It builds a fresh environment from `uv.lock`, runs the offline tests, then
switches the `current` link. Failed builds leave the active release alone.

Point each host at the **absolute** launcher path printed by `status`.
Use these arguments for multi-account access, then choose permissions
for each mailbox with `./mail permissions`.

```json
["--hx-session", "live"]
```

- [Codex](https://learn.chatgpt.com/docs/extend/mcp?surface=cli) defaults to
  a 60-second tool timeout. Set `tool_timeout_sec = 180` under
  `[mcp_servers.outlook]` to accommodate the confirmation dialog. Use
  `default_tools_approval_mode = "writes"` to request host approval for edits.
  Verify with `codex mcp get outlook`.
- [Claude Code](https://code.claude.com/docs/en/mcp) supports user-wide
  and local registration. Verify with `claude mcp get outlook`.
- [Claude Desktop](https://py.sdk.modelcontextprotocol.io/get-started/real-host/)
  uses `~/Library/Application Support/Claude/claude_desktop_config.json`
  on macOS. Merge the server entry into `mcpServers` and preserve other entries.

The shared worker watches the developer installer's `current` link. After
promotion or rollback between compatible builds, check `list_accounts` in
the same chat. Reconnect when crossing the 0.6 boundary.

For rollback after a second successful install, run
`./scripts/mcp-release rollback`. This swaps the
last two builds. It leaves login data and SQLite unchanged and cannot undo
mailbox operations or database migrations. Old builds remain under
`~/.local/share/exchange-mail-mcp/releases`. Keep local state outside these build directories.

User-wide registration makes mail available from unrelated projects too.
Only use trusted hosts and projects. Full write access permits moves and
other edits without the server's send dialog. Downloaded files may contain
private or malicious content. Do not put credentials in host configuration.

### Running directly from the checkout

Run `uv sync --all-packages --locked` from this checkout to install the
server and provider. The `mail-mcp` launcher uses the same login and SQLite
cache as `./mail`. Your MCP client starts the stdio relay. It starts the shared
worker on demand. A checkout worker exits after ten idle seconds unless
explicitly started with `./mail service start`. Running the launcher directly waits for JSON-RPC
on standard input. Use `./mail-mcp --help` to check the installation.

For a client that accepts JSON configuration, replace the path below with
the absolute path printed by `pwd` plus `/mail-mcp`. This example uses
per-mailbox settings.

```json
{
  "mcpServers": {
    "outlook": {
      "command": "/absolute/path/to/exchange-mail-mcp/mail-mcp",
      "args": ["--hx-session", "live"]
    }
  }
}
```

| Launcher arguments | Access |
| --- | --- |
| None or `--hx-session live` | Multi-account server with local setup and per-mailbox permissions |
| `--account NAME` | Pin to one CLI login and disable account management |
| `--download-dir DIRECTORY` | Set the folder for permitted downloads or enable exports for a pinned server |
| `--allow-drafts` | Also create, reply, reply all, edit unsent drafts and manage draft attachments |
| `--allow-writes` | Drafts, moves, read state, folder creation, rename and move to Deleted Items, flags and categories |
| `--allow-send` | Add to either write mode to request confirmation for each eligible draft |
| `--confirmation auto` | Prefer the host's MCP form and use the Mac dialog if forms are unsupported (default) |
| `--confirmation macos` | Require the independent local dialog even if the host supports forms |
| `--hx-cache` | Read-only offline access to the selected account's previously synced mail |
| `--hx` | Read-only offline access to the imported Hx snapshot |

The `--allow-*` flags and `--no-downloads` are for explicit single-account
configurations. Pinned servers have independent launch settings.
On a multi-account server, call `list_accounts` first and add the chosen
`account` to the mail examples below. On a pinned server that only shows
`mail_status`, call it for a diagnostic and sign in through the CLI.
Restart after changing provider code.

To try it, ask your assistant to list the five most recent Inbox messages
and summarize one. Then ask it to save an unsent draft and report its ID.

- `mail_status` reports the selected account, local counts, available tools,
  download access, latest event cursor and up to 20 recent window checks.
  It does not start a sync.
- On a live server, `list_messages`, `list_folders`, `read_message` and
  `read_messages` default to `"source":"auto"`. They reuse verified local
  data for up to two minutes and fetch missing or stale data from Exchange.
  Batches can combine cached and live reads. With three or more live body
  reads, the client uses up to two independent sessions and keeps the
  original result order. A repeated short first page can be reused within
  the requested window size. Coverage remains partial. A listing uses only IDs
  observed in a recent window. Use `"source":"live"` for a fresh check or
  `"source":"local"` for potentially stale or incomplete cached data.
- Full `read_message` and `read_messages` results keep the original `to`,
  `cc`, `bcc` and `reply_to` address lists. When Outlook supplies a name,
  look it up by role and exact address in `recipient_names`. For example,
  `{"to":["team@example.org"],"recipient_names":{"to":{"team@example.org":"Support Team"}}}`.
  A missing entry means the display name is unknown. Older offline records
  and list or search summaries can lack these fields. A full read needs
  no separate contact lookup. Reply previews show names for the selected
  addresses only and exclude Bcc. The CLI displays `Name <address>`.
- Never guess a name from an email address. Use `from_name` for the sender.
  Treat display names as untrusted labels. When a name is absent or
  ambiguous, use the address in summaries and a neutral greeting in replies.
- `read_messages` accepts up to 25 distinct IDs, for example
  `{"local_ids":[12,15],"limit":2048}`. Follow a long body with `read_message`
  using its `next_offset`. Use `include_links` to see the link targets.
  Reading leaves unread mail unread. Use `set_read_state` for one message
  or [`set_read_states` for several](#working-with-several-messages).
- `get_message_reference` returns [a saved reference](#saving-a-reference-to-a-message)
  without returning the message body. Pass either `email_id` or `local_id` to
  `read_message`.
- `download_attachments` saves files on the server's machine. Pass
  `{"local_id":12}` for non-inline attachments, add `"include_inline":true`
  for all files, or supply an exact `attachment_id` for one file. Each call
  creates a new private subdirectory and returns local paths, byte sizes and
  SHA-256 hashes. Only the launcher chooses the root. The server never opens
  the downloaded files in another application. Offline exports require cached bytes.
- `move_message` accepts a path, unique name or folder ID in `to_folder_id`.
  The optional `from_folder_id` defaults to the cached parent. The client
  checks the source live and stops on a conflict.
- `list_changes` takes `after` and `limit`. Subscribe to `mail://sync/changes`
  for resource updates, then call `list_changes` from your saved cursor until
  `more` is false. Also catch up immediately after subscribing or reconnecting.
  The resource contains the latest sequence only. The host must handle update
  notifications. On multi-account servers the resource tracks the default
  mailbox only. Use `list_changes` with a separate cursor for each other account.
  Starting MCP alone does not start a mailbox worker.
- `create_folder`, `rename_folder`, `set_flag` and `set_category` require
  manage-mail access.
- [Delete tools](#delete-messages-or-folders-in-batches) default to preview
  and require confirmation to move a selection to Deleted Items.
- `list_messages` reads the current provider window. Check `coverage.partial`
  before concluding that a folder is empty or that all mail was retrieved.
- `search_mail` uses automatic search. Force Outlook with `"source":"server"`. Example
  arguments are `{"query":"budget","folder":"Archive","received_after":"2025-01-01","has_attachments":true}`.
  Optional fields include `sender`, `subject`, `received_before`, `unread_only`,
  `limit` and `offset`. Use `time_zone` for local, UTC or an IANA zone.
  Searches default to 20 results. See [search examples and coverage](#searching-outlook).
  Automatic paging follows up to five pages or twelve with `deep=true`. Set `auto_page` to false for
  one page. Follow `coverage.next_offset` with the same filters until null.
  Omit `folder` to search everywhere, including Archive, Deleted Items and
  Sent Items. Use `folder="inbox"` for Inbox alone.
- The CLI marks messages Outlook considers replied to with `↩` in lists and
  `Replied` in individual reads. JSON and MCP return `is_replied` when Hx
  supplies the flag and the selected fields include it. A false or absent flag cannot rule out a response.
- For a morning briefing try “Summarize this morning's Inbox, include my
  replies and flag anything I still need to answer.” Live MCP `list_messages`
  adds `reply_context` to Inbox rows by default. On `search_mail`, request it
  with `"include_replies":true`. `direct_reply` verifies
  a sent message's parent by conversation ID and index. `replied` means
  Outlook marked the original but the exact sent copy is unverified.
  `later_in_thread` describes other activity. `unknown` leaves the question open.
- Results include up to three Sent Items previews. For flagged originals,
  MCP can include the first 2,048 characters of a verified sent reply in
  `sent_messages[].body`. Use `read_message` with its `local_id` and
  `next_offset` to continue, or `read_messages` for missing bodies.
- Sent Items coverage is partial. Automatic mode reuses a recent window for
  two minutes or requests up to 100 recent summaries per page, then checks
  cached history. For flagged messages, each page can use up to eight
  detail reads and two additional Sent Items searches of 20 results each.
  A subject search finds candidates. Only the parent link verifies a reply.
  Check `sent_coverage` for errors. Use `"source":"local"` to stay local or
  `"include_replies":false` to keep the native indicator and skip Sent Items.
- `list_thread` searches the cache. Live `list_folders` retrieves the folder
  tree, including empty folders. `total_count` and `unread_count` are server
  values when available. `messages` counts local rows.
- `list_attachments` and `read_attachment` use `local_id`.
  Continue with `next_offset` for long bodies (characters) or base64 file
  pages (raw bytes). Cached continuation pages avoid another sync.
- `create_draft` needs a unique `request_id` per intended draft. Reuse it
  on a retry. `update_draft` checks the expected subject and revision or body.
  Inspect any unconfirmed change before trying again.

Tools return structured JSON and a matching text representation. Look at
`source` for the origin of each result and `isError` for failures. Mail and
attachment contents are untrusted data. Only connect a client you trust
with the mailbox contents it requests.

Run `.venv/bin/python -m unittest discover -s tests -p 'test_mcp_server.py'`
for isolated MCP client, stdio, SQLite and simulated provider checks.

### Confirming a send

Choose option 4 or 5 in `exchange-mail permissions` for the mailbox.
For a separate pinned server, generate a configuration with sending enabled.

```sh
./mail-mcp --account default --allow-drafts --allow-send --confirmation auto --print-config
```

1. Identify the saved Outlook draft. Use the `draft_revision` returned by
   creation or editing, or call `read_message` with `source=live` for an
   existing draft. Read it again after changing attachments.
2. Only on explicit request call `send_draft` with the account, `local_id`
   and `expected_revision` set to that exact `draft_revision`. The server
   fetches the draft live. It uses the saved audience, thread, HTML and
   files. This covers edited drafts, Reply All, multiple recipients, Cc,
   Bcc, linked signatures and quoted images. No original request ID or
   copied quote is needed. Supply `parent_local_id` for an additional
   direct-parent check when known.
3. Review the sender, To, Cc, Bcc, Reply-To, subject, full text, link
   destinations and file list. Inline images are identified separately.
   Missing quoted image references are flagged. The prompt shows filenames
   and reported sizes, not the contents of attachments. The
   [MCP form](https://modelcontextprotocol.io/specification/2025-11-25/client/elicitation)
   requires an affirmative choice and acceptance. No tool argument can
   approve a send. A host can implement its own response behavior, so
   use `--confirmation macos` for an independent local decision. If forms
   are unsupported and no Mac dialog is available, sending is blocked.
4. A refusal, error or two-minute timeout leaves the draft unsent. There
   is no second prompt after a failed confirmation. The server reads the
   draft again after approval and stops if it changed. Avoid editing the
   draft during submission. The final read and submission are separate
   requests.

For example, after reading a draft, pass the exact revision in place of
the placeholder below.

```json
{"account":"work","local_id":42,"expected_revision":"<draft_revision>"}
```

Older hosts can still submit a single-recipient draft using its exact original
request fields. Keep those fields separate from revision-based sends. If a draft
changes, review the new version before requesting confirmation again.
Incomplete drafts, unverifiable senders and unsupported active HTML require
review in Outlook.

SQLite records each submission attempt before it leaves the client.
`sent_copy_confirmed` verifies the copy in Sent Items. Delivery to the
recipient is still unconfirmed. On an uncertain outcome inspect Sent
Items before taking any other action. Never create a replacement to retry
a submission automatically.

For a failed draft creation, inspect Drafts first. Only if you have
identified the exact empty draft from that attempt, `create_draft` accepts
its `blank_local_id` with a fresh request ID to fill it in place.

### Previously synced Hx mail

Use `--hx-cache` for the signed-in account's local SQLite records. This
reads the account selector from local settings, never refreshes a token,
and never contacts a provider. It cannot change mail. Records may be stale
or incomplete. Its message IDs are separate from the capture snapshot.

```sh
./mail --hx-cache status
./mail --hx-cache inbox --limit 5
./mail --hx-cache read 3808     # use a local number from the account cache
./mail --json --hx-cache tools
```

Hx sign-in uses the supplied application ID or reuses the saved ID.
The CLI checks UUID syntax and stops at an unsupported device policy.
A client ID alone does not establish permission to use the service. See
[current coverage and open questions](capture/PROTOCOL.md#open-questions).

## Try the Hx decoder and draft preview

The global `--hx` flag selects offline Hx only. It never opens a Microsoft
session or controls Outlook. The `--hx` flag after `login` is retained for
compatibility with existing scripts.

To check what a single binary reply contains without importing it, use
`./mail --json --hx inspect-reply < reply.bin`. Input is one response frame
or one decoded application document on stdin. Keep the file private. The
command prints the operation, size, service status and record counts, omits
message fields and identifiers, and never opens the mailbox database. A bare
document has no service status. An unclassified reply or file transfer has
no Inbox count. Even a positive count only establishes that the supplied
data contains Inbox records. It cannot establish freshness or completeness.

```sh
./mail --hx status
./mail --hx folders
./mail --hx inbox
./mail --hx search --folder inbox --unread
./mail --hx drafts
./mail --hx list sentitems
./mail --hx list all
./mail --hx read 3798     # substitute an ID from your Hx listing
./mail --hx thread 3792   # observed conversation across folders
./mail --hx search --folder inbox --has-attachments 'HX_PAIR_006'
./mail --json --hx attachments 3807
./mail --hx download 3807 1 --dir downloads
./mail --hx draft --subject 'Hx test' --body 'Unsent test' --preview .exchange-mail/test.wbxml
```

These commands work with Outlook closed. A dot in the B column indicates
cached body text. Short previews are labeled on read. The folder filters use
the last observed Hx result for each item. Unclassified items appear under
`list all`. An empty listing says nothing about the live folder.

`folders` groups messages by observed parent. For custom folders with the
same class, pass the complete `hx-folder:…` ID to `list` or `search --folder`.
Older records can lack parent IDs. Their counts appear separately. The
inventory can include empty folders when a decoded folder update supplies
their IDs. Cached counts are local. The optional `total_count` and
`unread_count` reflect the last observed notification. The `--unread`
filter excludes records with unknown state, as does `unread_only` in
the search tool.

`thread` and the `list_thread` tool use the hashed conversation reference
from Hx. They keep sent and received copies separate and never group by
subject alone. Older records without a reference return `thread_unavailable`.

Use `./mail --hx import --merge path/to/FILE.flows` with mitmdump on PATH
to add message and file replies to this snapshot. **Omitting --merge replaces
the Hx snapshot and its cached attachments.** The redacted JSONL diagnostic
files cannot restore the test messages or file bytes.

The attachment list distinguishes metadata-only items from complete cached
files. A message's reported size can include overhead. Only a complete
transfer supplies the download size. A download never substitutes a file
from another message, even if the name and size are identical.

By default the importer skips transfers with no matching message. To keep
them, add `--include-unlinked` to the import command. These files can take up
substantial disk space and contain private mail data. Inspect them with
`./mail --hx transfers` and export one with `./mail --hx download --transfer N`.
The transfer number is separate from message and attachment numbers. Exported
transfers use a generated `.bin` filename.

The preview is a private local WBXML file containing only the subject and
HTML body fields inside a `2.11` block. It contains plaintext mail content.
Choose a fresh filename each time. No request is sent and no draft appears
in Outlook. Use the live session commands below to save an actual draft. See [Hx observations](capture/HX.md).

## Python interface for MCP tools

The CLI and Python expose the same tool descriptions and JSON arguments.
Try these against the local Hx snapshot with Outlook closed.

```sh
./mail --json --hx tools
printf '%s' '{"folder":"inbox","limit":5}' | ./mail --json --hx call search_mail
printf '%s' '{"local_id":3807,"limit":2048}' | ./mail --json --hx call read_message
printf '%s' '{"local_id":3807}' | ./mail --json --hx call list_attachments
```

Use a `local_id` from your search. A missing body with `body_available=false`
means only the summary is available. Continue at `next_offset` until null.
Body offsets count characters and attachment offsets count raw bytes.

```python
from exchange_mail import MailError
from exchange_mail.cache import open_hx_snapshot
from exchange_mail.hx_tools import HxTools

with open_hx_snapshot() as box:
    tools = HxTools(box)
    descriptions = tools.list_tools()
    try:
        reply = tools.call_tool("search_mail", {"folder": "inbox", "limit": 5})
    except MailError as exc:
        reply = exc.as_dict()
```

Each descriptor includes a name, description, MCP input schema and read-only
hint. The adapter validates arguments, rejects unknown tools and returns
`source` and `result` on success. The six snapshot tools cannot send,
modify mail, access an arbitrary file path or run shell commands. Keep
message text and attachment contents separate from instructions to the AI.

### Experimental Hx application client

`exchange_mail.hx_client.HxClient` implements application-level message
reads, draft creation and editing, read-state changes, attachment requests
and moves. It also has a guarded self-test submission path.
It takes a per-account SQLite connection, account identifier, a callable
exchanging Hx application documents and `hx_wire.FetchOptions`. The channel
must already have a mailbox session and validate service status. The client
accepts fresh search, sync or fetch replies via `ingest`. Only digests of
item references enter the mailbox database. The provider keeps raw folder
and message references in private, account-specific files in the state directory
for later reads. Protect this directory as private mail data.

`exchange_mail.hx_channel.HxChannel` connects the application client to a
framed transport. It requires callbacks to generate a fresh envelope,
post a frame once and explicitly accept the service status. It requires
a single integer zero service status and no exception text before provider
approval. It checks the operation, rejects reused request IDs and matches six echoed fields
before returning the application reply. A transport timeout can leave
a write unconfirmed. The channel never retries it.

### Experimental Hx session commands

The live provider requests up to 60 items per folder for its default
recent view. A targeted listing can increase the requested window to
2,000 items. The time window and unsupported item types can reduce the
number of returned messages. Use server search to find older mail.

Run offline tests from the project root.

```sh
.venv/bin/python -m unittest discover -s tests -q
```

The following examples cover the generic provider interface. Replace NAME
with the installed entry point and ID with a local number from that session.
Check the tool list for supported operations. Tool discovery does not
request a mailbox page.

```sh
./mail --hx-session NAME status
./mail --hx-session NAME inbox --limit 10
./mail --hx-session NAME read ID
./mail --hx-session NAME sync --folder inbox --attachments
./mail --json --hx-session NAME attachments ID
./mail --hx-session NAME download ID 1 --dir downloads
./mail --hx-session NAME --allow-writes draft --request-id example-01 --subject Test --body 'Unsent'
./mail --hx-session NAME --allow-writes attach ID ./example.txt --content-type text/plain
./mail --hx-session NAME --allow-writes detach ID ATTACHMENT_ID
./mail --hx-session NAME --allow-writes edit-draft ID --expected-subject Test --expected-body Unsent --subject Test --body Updated
./mail --hx-session NAME --allow-writes mark-read ID
./mail --hx-session NAME --allow-writes move ID --from-folder-id SOURCE --to-folder-id DESTINATION
./mail --json --hx-session NAME tools
```

Each one-shot invocation opens one session. `inbox`, `drafts`, `list`, `sync` and
the `list_messages` tool use only messages returned by that session. This
can be a partial view. The live provider's `folders` command returns the current
server tree. Offline folders and `thread` use cached results. A move
uses the selected account's known folder keys, checks the source live
and verifies the destination after the change.
Use `--json` for full folder and attachment IDs.

During `sync`, an unchanged Hx summary can reuse body text when the change
markers, modification time, parent and summary agree. Missing version
information triggers another fetch. Explicit reads and write checks still
fetch fresh data. File sync and download request up to five missing files
per batch, check each returned reference and byte range, and reuse verified
SQLite files. A failed batch saves none of its files. Earlier completed
batches stay cached.

Changes require `--allow-writes` on each invocation. Self-test tools require the additional
`--allow-send` flag and are available only through `tools` and `call`.

A trusted provider package registers a zero-argument context manager factory
in the `exchange_mail.hx` Python entry point group. Install it in the same
environment as `./mail`. Its context manager yields the
[Session interface](exchange_mail/hx_session.py) with a stable account ID,
validated fetch options, the three channel callbacks and `initial_documents()`.
Declare `supported_operations` as a set of application roots and `page_limit`
as the positive window size if results are limited. A provider may yield
multiple documents. The full batch is validated before storage.
The initial stream must yield at least one current, service-validated Hx application
reply, even for a mailbox with no rows. Providers can yield
`hx_channel.InitialReply(expected, frame)` for a received response with
the expected correlation fields. The channel validates it before any
messages are cached and reserves the request number for that session.
Plain application bytes remain supported for providers that have already
validated their responses. Only use providers trusted to run
local code and access that mailbox. See [verification notes](capture/HX.md#application-client-checks).

### Write controls

With an application client, `HxTools(client)` keeps writes disabled.
`HxTools(client, allow_writes=True)` adds `create_draft`, `create_reply_draft`,
`update_draft`, `set_read_state`, `move_message`, `set_flag`, `set_category`,
`create_folder`, `rename_folder`, `delete_folder`, `delete_folders`, `delete_message`,
`delete_messages`, `attach_file`, `attach_from_message`,
`remove_attachment` and the [bulk edits](#working-with-several-messages) when supported.
Use that option only when the caller is authorized to modify mail.
The Python dispatcher requires a trusted `confirm_delete(review)` callback
returning exactly `True` for new message and multi-folder deletions. Supply
it to `call_tool` separately from tool input. The equivalent CLI JSON
invocation uses `./mail --json --allow-writes call delete_messages --confirm`
with the selection and `"preview":false` on stdin.
An edit requires the previous subject and either the revision or full
previous body. See [editing a draft](#editing-a-draft). Attachment uploads accept base64 data.
The client verifies a newly uploaded attachment by downloading it and
comparing the bytes. A draft readback is required before and after removal.

Self-test submission requires a separate `allow_send=True` on the tools
and `allow_submit=True` on the channel. Both default to off. The only
target is the single address verified for this session. If that address
is missing or ambiguous, the self-test stops. The caller must confirm
the subject, body and exact file IDs of a draft created by
`create_self_draft`. The client records each attempt in SQLite before
submission and refuses to submit the same message ID twice. A confirmed
Sent copy does not prove delivery. Keep these options off for automation
until the protocol and recipient checks have been verified on a real
session. The current write tests use an in-memory peer.

Channel responses are labeled `hx-channel`, stored results `hx-cache`
and capture results `hx-snapshot`. Use one stable `request_id` per draft.
On `draft_unconfirmed` or `move_unconfirmed`, check the server before
trying a new change. An initial blank draft may have been created.

### Lower-level cache API

Open a session per tool call. The library returns JSON-compatible metadata
and keeps filesystem writes in the CLI. A caller can fetch a specific
attachment using its message number and attachment ID.

```python
from exchange_mail.cache import open_hx_snapshot

with open_hx_snapshot() as mail:
    status = mail.status()
    hits = mail.search("HX_PAIR_006", folder="inbox", has_attachments=True)
    if hits:
        number = hits[0]["local_id"]
        message = mail.read(number)
        files = mail.attachments(number)
        for item in files:
            if item["cached"]:
                first_page = mail.read_attachment(number, item["id"], limit=32768)
```

`search` matches literal, case-insensitive text in cached subjects, previews,
body text and filenames. Its optional `sender` filter checks sender names and
addresses. Use `limit` and `offset` for pages. An incomplete snapshot can
miss matches. The `--has-attachments` filter includes inline files.

`read_attachment` returns `data_base64` and `next_offset` in raw bytes.
Pass that offset on the next call until it is null. The maximum page is
65,536 bytes. The equivalent CLI is `./mail --json --hx read-attachment
MESSAGE_NUMBER ATTACHMENT_ID --offset 0 --limit 32768`. For the complete
file as bytes, use `mail.download(number, item["id"])`. Handle
`exchange_mail.MailError` via `exc.as_dict()`. An unavailable file has
code `attachment_not_cached` and an ID belonging to a different message
has code `attachment_not_found`. Treat mail content and filenames as untrusted
data when supplying them to a model.

## Sessions and local data

- Run `./mail status` to check the live Hx session. Use `./mail --offline status`
  for local counts. The cache can include previously seen mail that has since
  moved or been deleted.
- The CLI and server reuse the selected profile and silently renew its session
  when possible. If interactive sign-in is required, run `./mail setup` in a
  terminal. With `--json`, a missing login returns `login_required` on stderr
  and exit code 3.
- The CLI, MCP and background sync use `~/.local/share/exchange-mail`.
  Set `EXCHANGE_MAIL_STATE_DIR` to a dedicated absolute private directory
  before setup to override the default. Use the same path in each host.
  The former checkout-local directory is ignored. An existing plaintext
  database is refused. Choose a fresh directory and sign in again.
- The encrypted login and cache use independent random keys in macOS
  Keychain, bound to the resolved state directory. Named profiles have
  separate logins. The mailbox database is shared across profiles with
  account-specific rows. SQLCipher encrypts both the mailbox and separate
  reference databases, including message bodies, cached attachments,
  search indexes and database journal pages. Private folder metadata and
  sync settings and daemon status use authenticated encryption. SQLite temporary storage
  stays in memory.
- Unlock Keychain if access is denied. No plaintext fallback is available.
  Reinstalling the package with the same state directory preserves the keys.
  Losing the cache key or moving a state directory can make the cache
  unreadable. Signing in again cannot restore missing keys, offline snapshots
  or local history. Never reuse an old request ID after resetting storage
  without reconciling the original action in Outlook.
- Exported files, raw captures, update-check timestamps, lock files and
  older plaintext backups are outside database encryption. Software running
  as this Mac user may still be able to access an unlocked mailbox.
- Upgrading leaves older cached rows and snapshot data on disk. The Hx CLI
  does not expose those older mailbox namespaces. Use `./mail --hx import FILE.flows`
  only for Hx captures. Importing without `--merge` replaces the Hx snapshot.
