# Hx protocol map and implementation guide

This is a working map of the Outlook service channel implemented here.
The evidence comes from one primary Microsoft 365 mailbox, local Outlook
diagnostics and synthetic tests. Treat behavior on other tenants, versions
and mailbox types as unverified. Use the [runbook](README.md) for experiments
and [HX.md](HX.md) for the observations behind this map.

Encrypted local storage, agent registration and update checks are outside
the Hx operation map. See the [release guide](../RELEASING.md) and
[storage notes](../README.md#sessions-and-local-data).

The [Mac app](../native/README.md) uses the existing provider operations.
Its local review channel changes the approval handoff for `send_draft`.
It does not add an Hx command. Keep device policy and sign-in in the provider.

Baton routes Gmail and Yahoo accounts separately through [mail_provider.py](../exchange_mail/mail_provider.py),
[imap_tools.py](../exchange_mail/imap_tools.py) and [imap_client.py](../exchange_mail/imap_client.py).
IMAP operations have no Hx command numbers. Start with
[capabilities and routing](../exchange_mail/imap_operations.py). Check
[mailbox mutations](../exchange_mail/imap_actions.py), [draft replacements](../exchange_mail/imap_drafts.py),
[approval and submission reservations](../exchange_mail/imap_delivery.py),
[SMTP](../exchange_mail/imap_smtp.py) and [sync](../exchange_mail/imap_sync.py).
[Provider configuration](../exchange_mail/imap_providers.py) fixes TLS endpoints.
[Gmail extensions](../exchange_mail/gmail.py) require `X-GM-EXT-1`.
Use `X-GM-RAW` in a selected mailbox, `X-GM-MSGID` across labels,
`X-GM-THRID` for server threads and `X-GM-LABELS` for membership.
Store decimal IDs as strings. A message fetched in a custom Gmail label
can omit that label from its attributes. Include the verified selected
label in membership. After renaming, check cached aliases in other views
as well as the folder path. See the [live delivery and label checks](HX.md#2026-12-17--gmail-delivery-and-label-readback).
Check [Google's reference](https://developers.google.com/workspace/gmail/imap/imap-extensions)
before extending this path.
Use `tests/test_imap*.py`, `tests/test_gmail*.py`, `tests/test_desktop_gmail.py` and `tests/test_yahoo*.py` for offline peers and
cross-interface tests. Keep the account, folder, UIDVALIDITY and UID bound
together. Test SMTP with a fake server first. Never use a capture or
unattended approval to submit a message.

## Request path

All MCP sessions use [the shared worker](../exchange_mail/mcp_worker.py).
Keep protocol and mailbox code out of [the relay](../exchange_mail/mcp_relay.py).
A worker-wide limiter serializes profile selection, SDK tool calls and cursor
reads. The relay may restore MCP initialization and resource subscriptions
after reconnecting. Never restore a tool call or a confirmation.

The per-mailbox [sync worker](../exchange_mail/sync_service.py) runs separately.
On a mismatched read-only reply it discards the session, backs off and starts
from a newly validated window. Keep retry handling out of mutation paths.
[History](../exchange_mail/background.py) reopens the same account, folder
and date-range checkpoints. [Sync health](../exchange_mail/sync_report.py)
drives the CLI and MCP cache warnings.

Homebrew MCP and automatic sync workers share the
[launcher watcher](../exchange_mail/installation.py). The sync control loop
checks local executable changes independently of Hx events. On reload,
reopen the same saved job by its label and resume durable checkpoints.
Test with `tests/test_sync_upgrade.py`. No new wire command is involved.

```text
                                   mail-mcp → stdio relay
                                                   ↓ private Unix socket
./mail → mail_cli.py                      shared worker → MailBridge
        └───────────── open_session + HxTools ─────────────┘
                       HxClient / operation helpers
                       HxChannel ↔ live provider
                              ↕
                       Exchange service channel

Validated replies → account-scoped SQLite + private provider references
Push notifications → sync worker → fresh window + change journal → MCP
```

- [Session selection](../exchange_mail/hx_session.py) opens the
  `exchange_mail.hx` entry point named `live` from the
  [provider package](../hx_live_provider/pyproject.toml). The provider owns
  transport and session state. Some calls need a recent window, others
  only a directory or an exact stored item. Tool listing should fetch no mail.
- [HxTools](../exchange_mail/hx_tools.py) shares schemas and dispatch between
  the [CLI](../mail_cli.py) and [MCP bridge](../exchange_mail/mcp_server.py).
  Some CLI commands call the client directly. The MCP bridge separately
  gates editing, downloads and sending. Its multi-account mode binds
  the selected profile inside the serialized request and checks mailbox
  identity before a live operation. Each request rechecks mailbox permissions.
  `manage_permissions` and `manage_sync` start local reviews in Terminal.
  `sync_status` reads local progress. `sync_now` refreshes the existing
  Inbox window. [Automatic sync](../exchange_mail/background.py) reuses
  the existing listener, history scanner and file transfers. The account tools use
  [local settings](../exchange_mail/managed.py) and have no Hx commands.
- [HxClient](../exchange_mail/hx_client.py) coordinates operations,
  readbacks and storage. [hx_wire.py](../exchange_mail/hx_wire.py) builds
  application documents. [hx.py](../exchange_mail/hx.py) decodes messages,
  folder views and notification data. [HxChannel](../exchange_mail/hx_channel.py)
  validates single exchanges using the [live provider](../hx_live_provider/hx_live/__init__.py).
- [cache.py](../exchange_mail/cache.py) owns mailbox SQLite state. The
  [provider directory](../hx_live_provider/hx_live/directory.py) keeps
  private wire references. A `local_id` is a database row number. An
  `hx:` message digest or `hx-folder:` ID requires lookup. A portable
  [email_id](../exchange_mail/message_refs.py) encodes the mailbox-bound
  message key. Keep it private and pair it with the selected account.
  Never send a display path, digest or diagnostic alias as a wire key.

## Operation map

Read the columns separately. The application root is a WBXML page and tag.
The command is the integer selected by the provider's `COMMANDS` table.
The envelope family is `sync` for the listed requests except server search
(`search`) and the category list (`fetch`). None of these values can be derived from the others. The table
covers implemented paths, including provider-only and incoming operations.

| Application root | Command | Operation and public surface | How the result is checked |
| --- | ---: | --- | --- |
| `224.59` | 11 | Session initialization, internal | Provider-owned session setup. Keep this separate from feature work. |
| `0.44` | 6 | BeginSync, recent `list_messages`, Sent Items context, push subscription | Match folder and collection. Repeated short pages remain partial. |
| `4.28` | incoming | Notification batch, `watch`, daemon and `list_changes` | Validate established subscription, refresh affected state and record changes. |
| `4.30` | 31 | GetFolder, `list_folders` | Validate returned tree, including empty folders. No message scan required. |
| `13.31` | 94 | Fetch message, `read_message`, `read_messages`, attachment metadata | Match key, header, detail and parent per item. Pair display name `1.35` and address `0.58` within each To, Cc, Bcc or Reply-To detail record. Up to two independent read sessions preserve read state. |
| `32.36` | 243 | Server `search_mail`, historical `mirror` | Check IDs and scope per page. [Search verification](../exchange_mail/search_engine.py) trims UTC candidates, checks evidence and merges cached results. Follow `coverage.next_offset` only when `has_more`. |
| `2.34` | 23 | Attachment transfer, `read_attachment`, `download_attachments` | Check IDs, byte ranges and completeness before caching. |
| `2.6` | 12 | SaveDraft, `create_draft`, `create_reply_draft`, `update_draft` | Render plain text, Markdown or [validated HTML](../exchange_mail/html_body.py) and the optional local signature before quoted history into `2.11/0.37`. Check draft revisions before editing. Verify saved text, formatted HTML, signature markup, recipients and reply parent when available with a fresh fetch. |
| `0.34` | 4 | `attach_file`, `attach_from_message` | Verify draft and downloaded bytes. Embedded signature PNGs also use inline flag `0.38` and ContentId `0.39`. |
| `0.41` | 5 | `remove_attachment` | Reopen draft and verify the expected attachment set. |
| `2.28` | 18 | `set_read_state`, `set_read_states` | Check fresh read state and unchanged parent. |
| `4.45` | 37 | `move_message`, `move_messages`, `delete_message`, `delete_messages` | Match original message key and requested destination. Deletes select the class 4 folder from GetFolder. |
| `2.32` | 21 | `set_flag`, `set_flags` | The write returns an acknowledgement. The desktop reader separately checks the header at `46.49/78.35` after a fresh fetch. |
| `26.16` | 188 | `set_category`, `set_categories` | Read the target before and after one edit. Verify the full set of names in repeated `13.31/18.56/13.34/5.12`, parent and read state. Skip writes when already satisfied. |
| `6.55` | 56 | `list_categories` | Contentless fetch root. Parse complete `6.56` records with distinct IDs. |
| `26.22` | 190 | `create_category` | Preflight name and color, write once, match the new `5.12` record by ID in a fresh list. |
| `26.23` | 191 | `delete_category` | Preview exact name. Revalidate the approved ID, name and color. Compare both returned and freshly fetched lists to the original minus that entry. |
| `2.19` | 13 | `create_folder` | Check result codes and new key. Refresh tree to independently verify. |
| `4.50` | 41 | `rename_folder` | Validate empty acknowledgement and update cached path. Refresh tree for verification. |
| `2.26` | 17 | `delete_folder`, `delete_folders` | Move to Deleted Items only. Check same ID under the expected parent and verify descendant links. |
| `1.62` | 10 | `send_draft` via separate opt-in and user confirmation | Check the saved draft revision, review recipients, links and files, fetch again after confirmation, reserve once and check the sent copy. Reconcile uncertainty before any further action. |

The [reply indicator test](HX.md#2026-12-15--outlook-for-mac-reply-indicator-and-thread-expansion)
observed `1.19` on the original header after replying, including the
Inbox, push, search and detail paths. A search summary can carry this
flag without a conversation index. No lookup by conversation ID has been
verified.

MessageHeader `1.19` maps to `is_replied` for values 0 and 1. A `32.36`
search can omit `64.15`. For flagged originals, targeted `13.31` reads
can recover the original and child indices and the actual reply text.
A bounded `32.36` Sent Items subject search can find older candidates.
Require the same mailbox, conversation ID and immediate index parent
before attaching sent text. A native flag alone leaves the copy unverified.

Read operations reuse a successfully initialized connection within a call,
including when no device number is returned. The second batch reader has
its own session and request sequence. Only the caller writes the cache.
A `32.36` snippet can differ from the `0.44` preview. Require matching
header and body change markers, modification time and message metadata
before reusing text. See [read tests](../tests/test_read_performance.py).

### Writing Style

The managed MCP tools for writing profiles use local encrypted settings.
Only `analyze_writing_style` reads mail. After human review it reuses the
existing Sent Items search (`32.36`) and bounded detail reads (`13.31`).
It verifies folder, author, dates and draft state before redaction. Never
substitute an all-folder query. See `exchange_mail/style_learning.py` and
`tests/test_writing_style.py`. No new Hx command is required.

### Provider entries without a public operation

These entries exist in `COMMANDS` but have no one-shot channel route or
public tool. Treat their semantics as unverified. The next useful step
is a controlled observation tied to a specific Outlook action.

| Application root | Command | Evidence |
| --- | ---: | --- |
| `19.6` | 126 | Provider mapping only |
| `34.20` | 253 | Provider mapping only |
| `6.53` | 55 | Provider mapping only |
| `10.38` | 89 | A fetch returned settings and HTML. Its role is uncertain. |
| `38.21` | 11454 | Provider mapping only |

Check the channel allowlist and tool capabilities before claiming support. For example,
`40.53` in Outlook traffic carried a list of known subscriptions. The actual
folder directory came from `4.30`. The [folder evidence](HX.md#folder-mapping)
explains the distinction. A local `list_thread` uses cached conversation
data. MCP Inbox lists and searches with `include_replies=true` can refresh a single Sent Items window
and match conversation IDs locally. A direct parent match also requires
the conversation index relationship. See [reply context](../exchange_mail/reply_context.py)
and [synthetic checks](../tests/test_reply_context.py).
[Bulk operations](../exchange_mail/bulk.py) run individual edits in
one session. A batch of files in `2.34` does not prove native bulk mail edits.

[Recoverable deletes](../exchange_mail/deletions.py) preflight the entire
selection. MCP requests one confirmation for the plan, then rechecks the
directory and verifies each move. See [test_deletions.py](../tests/test_deletions.py)
for cancellation, target changes and partially completed batches.

## Reading a frame

Use [hx_frames.py](../exchange_mail/hx_frames.py) for framing and field
decoding. The summary addon is a diagnostic classifier. Its classifications
alone cannot validate a live reply.

1. A single inner frame starts with three unsigned little-endian 32-bit
   lengths for the envelope, application document and their sum. Check all
   lengths and bounds before slicing. `split_request` also checks the
   outer request markers. A normal one-shot response uses `split` directly.
2. The documents use a WBXML-like encoding. `_fields` yields ordered
   `(path, value)` pairs. `None` marks an element opening. The same path
   may then have a string, integer or opaque byte value. Preserve repeated
   fields and parent boundaries. Converting a whole message list to a
   dictionary loses records. An empty element, a missing element and a
   numeric zero can have different meanings.
3. The envelope root is `255.5`. The channel checks echoed correlation
   fields, a fresh request number, family, service status, exception state,
   provider acceptance and the expected application root. HTTP 200 alone
   cannot establish any mailbox outcome. Do not log envelope values.
4. Validate the application result separately. For example, a draft
   response can contain `0.8` type fields. Treat them according to the
   complete parent path. Acknowledgement and independent readback are
   distinct evidence.
5. For push, use [stream.py](../hx_live_provider/hx_live/stream.py).
   A chunk can contain partial or multiple frames. The listener handles
   opening and subscription frames before accepting notifications.
   [sync_service.py](../exchange_mail/sync_service.py) reconciles the
   window, tracks changes and handles reconnects. A window exit can be a
   move, deletion or aging out. See the Direct Hx push section of [HX.md](HX.md).

### Offline exercise

Inspect a synthetic folder rename in the application layer. This prints
only paths and types. It needs no Outlook installation, login or capture.

```sh
.venv/bin/python - <<'PY'
from exchange_mail import hx_frames, hx_wire
doc = hx_wire.folder_change("Example", target=b"synthetic-folder")
for path, value in hx_frames._fields(doc):
    print(path, "element" if value is None else type(value).__name__)
PY
```

Look for `4.50/1.21/21.27` with a binary folder reference and
`4.50/0.36` with a string. To see a correlated request and reply, run
the folder tests and follow `Peer` in [test_hx_session.py](../tests/test_hx_session.py).

## Adding an operation

### 1. Define and observe the behavior

Write the proposed CLI command, MCP arguments, expected output and
independent success check first. If existing calls already provide the
behavior, compose them and skip new wire work. For example, begin a
folder restore investigation by comparing a normal folder move with
a move out of Deleted Items. The existing delete command only supports
moving **into** Deleted Items. A message move cannot be assumed to move a folder.

For a protocol gap, use the [mitmproxy runbook](README.md) to isolate one
authorized action and a control. Compare the root, command, family,
field order, repeated elements, types and reply. Distinguish UI hints,
background fetches, request acknowledgements and independent server state.
Do not guess command IDs against a live account.

### 2. Build the smallest synthetic exchange

- Use [test_hx.py](../tests/test_hx.py) for `element`, `binary`, `text`,
  `envelope` and `reply_envelope`. Use [test_hx_writes.py](../tests/test_hx_writes.py)
  for `number`. Use invented keys and example addresses. Build expected
  bytes independently of the encoder under test.
- Assert the input shape, expected reply and failure behavior. Cover
  mismatched identity, duplicate fields, truncation, unexpected status,
  empty results and a wrong parent as applicable. Confirm no partial data
  is committed on validation failure.
- Add the application writer in `hx_wire.py` and a bounded decoder in
  `hx.py` or the domain module. Register a verified one-shot operation in
  `COMMANDS` and `hx_channel._FAMILIES`. Keep incoming notifications in
  the stream decoder. Extend `hx_flows.py` only if offline import is intended.

### 3. Implement behavior once, then expose it

- Put shared logic in `HxClient` or a focused helper. Reuse
  [hx_folders.py](../exchange_mail/hx_folders.py) for a directory-only
  write pattern, [hx_search.py](../exchange_mail/hx_search.py) for paging,
  [hx_attachments.py](../exchange_mail/hx_attachments.py) for ranges and
  [drafts.py](../exchange_mail/drafts.py) for draft reservations.
- Add all required roots to `hx_client.TOOL_OPERATIONS`, including preflight
  and readback. Check `hx_session.open_session` for initial sync, targeted
  reads, folder resolution and account binding. Avoid fetching the Inbox
  for a directory-only tool.
- Define the JSON schema, defaults, validation, annotations and dispatch
  in `hx_tools.py`. Reject unknown fields. Add CLI arguments, validation,
  required tool mapping, execution and human-readable output in
  `mail_cli.py`. Keep JSON stdout machine-readable.
- In `mcp_server.py`, check `MailBridge._descriptors`, access allowlists,
  cancellation and any special routing. A read-only tool can be visible
  without an explicit write allowlist. Assign each mutation to the intended
  access level. Preserve independent send approval and review restrictions.
- Preflight writes against a fresh target, check cancellation, attempt
  each mutation once and verify via a fresh server read when possible.
  Report acknowledgement-only results explicitly. A timeout must not cause
  a second mutation. Keep account-specific cache updates, search
  invalidation and journal events consistent with observed state.

### 4. Prove the behavior

```sh
.venv/bin/python -m unittest discover -s tests -p 'test_folder_actions.py' -v
.venv/bin/python -m unittest discover -s tests -p 'test_mcp_server.py' -q
.venv/bin/python -m unittest discover -s tests -q
.venv/bin/python -m scripts.check_hx_map
git diff --check
```

[check_hx_map.py](../scripts/check_hx_map.py) compares both tables with the
provider and checks the single-reply routes used by public tools. Keep
each root in one table. The check runs offline and verifies registration
consistency only.

Cover CLI and MCP, default read-only access, draft-only access, write
access, offline mode, unsupported providers, cancellation, account
isolation and ambiguous writes. Check that permission failures issue
zero writes and that a timeout issues at most one. See
[test_folder_actions.py](../tests/test_folder_actions.py) for a worked
example and [test_live_write_guard.py](../tests/test_live_write_guard.py)
for transport-level tests.

For an authorized live check, stop the proxy first. Use the normal CLI,
a fresh process and the same test object. Check the cached result
separately. For discovery, use a temporary empty mailbox database and
empty reference directory without deleting the user's state. For a
deployed tool, verify the installed MCP catalog in a fresh connection.
Record which checks ran and which remain synthetic. Update this map,
the evidence log, the user guide and help output together.

## Calendar discovery

Experimental observations only. The implementation table above covers
mail. Calendar reads and writes are absent from the client, CLI and MCP.
See the [dated evidence](HX.md#2026-12-15--calendar-startup-and-week-navigation)
and the [read-only diagnostic](README.md#calendar-discovery).

| Hx frame | Candidate meaning from structure |
| --- | --- |
| BeginSync 6, `0.44/19.59/19.60` | Calendar subscription, with numeric push options `19.61` and sync options `52.49` |
| Request `0.44/19.59/21.56` | Separate calendar watermark with session and counter fields |
| Reply `0.44/21.62/1.25` | Calendar notification batch, previous and current watermarks `19.8` and `19.9` |
| Fetch 20338, `91.17`, alternate Hx channel | Address-scoped range with bounds `5.35` and `5.46` and target `102.12` |
| Reply `91.17/91.26` | Target `5.50`, repeated `112.23` records with the same bound tags |

The subscription names come from matching ordered tag trees to saved Osa
shapes. The range sample targeted a different address from the default
mailbox. It could represent availability or a linked calendar. Neither
observation establishes how to enumerate primary events. Keep the range
command out of the provider registry pending an independent test.

## Open questions

| Area | What would establish the next step |
| --- | --- |
| Folder move and restore | Compare two controlled parent changes. Verify the same folder ID and intact child paths in a fresh tree. |
| Flag readback | Confirm header values against a controlled live flag cycle, including completed tasks. Category verification is covered by the [message label experiment](HX.md#2026-12-16--assigned-category-readback). |
| Assigned category deletion | The [assigned name persisted](HX.md#2026-12-16--deleting-an-assigned-category) after master deletion. Long-term behavior, client rendering and recovery remain unknown. |
| Native multi-message operations | Observe a controlled selection and distinguish repeated single commands from one request with multiple records and per-item outcomes. |
| Historical sync and push | Compare bounded search counts with folder totals, test reconnect and reconcile moves beyond a recent window. |
| Other mailbox types | Verify directory scope and account isolation separately for shared and Online Archive mailboxes. |
| Other Outlook features | Establish that the feature actually uses Hx. Record separate services and unsupported cases before designing a tool. |

## Experiment record

Append a dated section to [HX.md](HX.md) after a useful experiment. Keep the
fields below even when the result is negative. Use synthetic examples.

```text
Date, platform, Outlook build, project commit
Question and prior evidence
Authorized test action, control and expected result
Diagnostic addon, filters and synthetic marker
Request family, command number, root, ordered paths and types
Reply status, root, application outcome and notification sequence
Independent verification and final test-object state
Scope tested, negative findings and remaining uncertainty
Implementation files, tests, exact next experiment
```
