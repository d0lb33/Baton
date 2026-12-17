# Outlook service-channel observations

These are dated observations from individual experiments. Some early
hypotheses and limitations have since changed. For current implementations
see the [Hx protocol map](PROTOCOL.md). For new experiments start with
the [mitmproxy runbook](README.md). This record uses synthetic test labels, relative
event order and aggregate results. Raw traffic, mailbox identifiers,
session values, filenames from local runs and message contents are omitted.

## 2026-12-17 · Writing Style

Synthetic tests covered a sparse Sent search hit, independent detail
readback, rejection of another sender and account-scoped settings.
Cached search text can lack recipient metadata needed for redaction.
Require a fresh detail read in that case. No live mailbox was sampled.
A future opt-in check should compare eligible message counts and dates
against a small known Sent window without retaining samples in logs.

## 2026-12-17 · Desktop mail and follow-up flags

Existing structural reports show `46.49/78.35` under the search message
header. The Outlook schema includes Flag and FlagStatus. The decoder uses
the existing flag writer's 2 (flagged) and 0 (clear) mapping. Other values
and absent fields stay unknown. Synthetic tests cover decoding, filtering,
and refusing to confirm a write without matching independent readback.
A controlled live comparison against Outlook for both transitions is still
needed. Existing MCP flag writes continue to report acknowledgement only.

Desktop sends reuse saved-revision review and the local Mac confirmation.
The synthetic peer covered cancellation, changed recipients, sent-copy
verification and duplicate prevention. No live sends were made.

## 2026-12-16 · Rich HTML draft readback

Saved a single unaddressed, unsent draft through the workspace MCP bridge
using `body_format=html`. A fresh `13.31` fetch confirmed the same revision,
no recipients, a matching subject, visible text and markup, including color,
a highlighted span, two font families, a table, a styled absolute link and
the configured new-message signature. This verifies storage through the
existing `2.6` operation. Client-specific display remains a visual check.
Synthetic peers cover HTML Reply All, a color-only edit retaining the quote
and a canceled send review. No live submission was attempted.

## 2026-12-16 · Outlook search evidence and response size

Read-only live checks of `32.36` and `13.31` used the existing signed-in
provider. Two unquoted terms produced 29 raw hits across two pages, 22
distinct messages. None contained both terms in the visible message text
checked. Eighteen had attachments. This does not identify which fields
Exchange indexed. A quoted phrase and a two-phrase OR expression returned
zero direct hits. Expanding the latter to grouped terms and rechecking the
original expression excluded 27 distinct candidates. A pre-2021 query
also returned zero results. A single-word control with the same cutoff
returned nine verified rows with both inline and structured local dates.

A 50-row subject search included nine signed messages and four meeting
notices. Header `64.18` distinguishes IPM.Note.SMIME.MultipartSigned,
IPM.Schedule.Meeting.Request and IPM.Schedule.Meeting.Resp.Pos. Reading
these summaries does not verify signatures or implement calendar actions.
Unknown item classes still count toward skipped hits. Deduplicate decoded
items separately from raw `20.54` counts. Never use the filtered count as
the next service offset. Keep mirror ingestion on the raw page interface.

For two live 50-row samples, UTF-8 JSON measured 58,494 and 57,880 bytes
in full mode and 12,082 and 14,581 in compact mode. These measurements
cover one serialized result, excluding MCP framing and any second copy in
structured content. Indexed local MCP calls took 11–15 ms. A 20-result
single-page live CLI search took 1.8 s. Three-page live calls took 3.3–4.8 s.
Timing depends on the connection, index and cache. Next experiment with
controlled fixtures should isolate attachment-only matches and compare
sent-date operators across time zones. See the [synthetic checks](../tests/test_search_experience.py).

## 2026-12-16 · Automatic sync upgrades

0.6.2 detects a stable local launcher replacement in each automatic worker.
A disposable LaunchAgent test verified the MCP startup handoff from a
simulated 0.6.1 job. A second test switched the executable under a quiet
worker and verified the same process reloaded with the same named account,
intact settings and the previous SQLite history checkpoint. The real 0.6.0
job matched the migration checks in a dry run with restart mocked. The
installed Homebrew build was left for the user to upgrade. No Hx or
authentication changes were needed.

## 2026-12-16 · Background sync recovery

A stopped automatic job had recorded a reply mismatch with a successful
process exit. The old installed job resumed streaming and continued its
existing Archive queue after a launchd kickstart. Version 0.6.1 discards
the mismatched read session, backs off and reconciles on a fresh session.
No validation, authentication, device or write behavior changed.

Synthetic tests cover the interrupted stream, preserved checkpoints, helper
failure, intentional shutdown and freshness warnings. A disposable macOS job
restarted after a simulated unexpected failure, then stayed stopped after
a clean exit. Check the installed worker version and counters after upgrade.
The specific server reply that triggered the original error remains unknown.

## 2026-12-16 · Shared MCP service

0.6.0 uses a private Unix socket and a shared worker for all MCP sessions.
The Hx command map is unchanged. The worker can retain an HTTPS adapter for
serialized reads per profile and login. Cookies and Hx initialization remain
operation-scoped. The mailbox sync job remains independent.

Two synthetic SDK clients and an isolated macOS LaunchAgent exercised a
launcher replacement during a pending call, tool refresh notifications,
separate declined prompts, restart and stop/start. No live Exchange traffic
was needed. Verify new tool visibility in real hosts on the next Homebrew
upgrade. A host may retain its original instructions or cache schemas.

## 2026-12-16 · Recipient display names

A read-only live fetch of a known message had separate name and address
children at `13.31/18.56/18.57/1.52/1.35` and `…/1.52/0.58` within one
To entry. The sender was a different person. One live MCP read confirmed
the named recipient in text and structured output. Cached batch and CLI
reads agreed. No contact search or extra network call was required.

The parser uses the same children under Cc (`1.54`), Bcc (`1.55`) and
Reply-To (`2.56`). Synthetic tests cover all four roles, ambiguous and
absent names, hidden recipients, Reply All and legacy cache entries.
Verify the remaining three roles against live records when suitable test
mail is available. Display labels never determine recipient addresses.

## 2026-12-16 · Markdown draft and quoted edit checks

A draft-only MCP session saved one recipient-free Markdown sample through
SaveDraft. A fresh fetch found one matching unsent item. The text matched
exactly. Exchange inserted a UTF-8 Content-Type head, reordered link
attributes and added spaces after CSS semicolons. The original byte check
reported an unconfirmed save. After comparing the markup structure and
text, a new fetch verified that same item. No second draft or send.

The installed client also reproduced a draft edit conflict when a host
copied nonbreaking spaces in a quoted signature as ordinary spaces.
Read-only reconstruction preserved the exact original signature with
both the full replacement and a reply-only replacement. No mailbox edit
was made in this check. The revision is a local digest of the complete
draft HTML and metadata, never an Exchange concurrency token. A read
and write remain separate operations. Reply All, stale revision rejection,
edited draft readback and send cancellation were tested with synthetic
peers. A live formatted reply edit and client-specific layout remain to verify.

## 2026-12-16 · Assigned category readback

The same unread self-sent test in Deleted Items retained a label missing
from the master list. A full fetch returned the exact text in
`13.31/18.56/13.34/5.12`. The folder window carried the same name in
`0.44/19.10/19.11/0.49/5.12`. A folder-scoped `32.36` subject search
returned the matching immutable message key without the label.

With permission, `set_category` added one existing standard category.
The verified readback and another session saw both names. A one-item
`set_categories` removal returned the original name alone. A fresh
session verified the original labels, unread state, folder, message
content and master list. No mail was sent. These observations establish
the repeated header field and both write directions for this mailbox.

Fresh folder and full reads expose an empty list when no name is present.
Search and partial updates can omit labels. Reuse known names only on
the same version and parent, or request missing details in the same
search call. No automatic per-result reads on default search. A fresh
stdio MCP session verified reads, listing, enriched search, a cached
bulk read and local category filtering. The offline CLI also matched
the restored label. All 324 tests passed. The next useful check is a
controlled push-only label change to test delta completeness.

## 2026-12-16 · Deleting an assigned category

With approval, selected a self-sent unread test message already in Deleted
Items. A fresh `13.31` fetch contained no test label. After one `26.16`
add, a new session fetched the same immutable message and found the exact
test name as text at `13.31/18.56/13.34/5.12`. Only then did the client
delete the reviewed master entry once with `26.23`.

Three separate post-deletion sessions each fetched the master list and
the same message, with waits of 6 and 20 seconds between checks. Each
`6.55` returned the 11 other entries with their original IDs, names and
colors. The deleted name persisted at the same message header path in
all three reads. The message ID, folder ID, unread state, subject, body,
sender, recipients and attachment metadata stayed unchanged. No new mail
was sent. The residual label was left in place for inspection.

The CLI and MCP category deletion warning now mentions this possibility.
This test did not establish long-term retention, how Outlook renders
the label, or how removal of a message label behaves with other categories
present. For a future separately approved check, assign two test labels,
remove one on the message, and verify the remaining names by fresh fetch.

## 2026-12-16 · Category deletion and color presets

The user approved deleting the single unassigned red category created by
the provider in the earlier experiment below. Two live `6.55` fetches
confirmed the same 13 records and one exact target. One direct `sync`
request, command 191, used root `26.23` and the target's text ID in
`0.9`. The correlated status-zero reply contained 12 repeated `5.12`
records using the creation reply layout. A fresh fetch confirmed the
target ID and name absent and all other ID, name and color triples
unchanged. A new stdio MCP process independently listed 12 categories.
No message mutation or additional test category was required.

The [Microsoft Outlook desktop preset table](https://learn.microsoft.com/en-us/graph/api/resources/outlookcategory#properties)
provides the naming convention for codes 0–24. Hx carries the number,
and client shades may vary. The blue sample in the original experiment
used code 22, which maps to dark blue. Standard blue uses code 7.
Nine distinct codes occurred in this live list. Six default-style names
matched the corresponding preset names. All 25 were exercised through
synthetic creation and readback, without creating 25 mailbox entries.

All 317 tests passed and the Hx map matched 25 commands and 33 tool
requirements. The [category tests](../tests/test_categories.py) cover confirmation,
cancellation, target replacement during review, wrong remaining entries
and lost responses. This first deletion used an unassigned category.
The subsequent test above checked a message with an assigned category.

## 2026-12-16 · Master categories

The user created two unassigned categories in Outlook for Mac, then
deleted the second. The [diagnostic](category_shape.py) saw two sync
requests with command 190 and root `26.22`. Each had one `5.12` with
empty `0.9`, text `6.57` and numeric `6.29`. The selected red had value
0 and the selected blue had value 22. A subsequent sync request used
command 191, root `26.23` and a single text `0.9`. The diagnostic did
not retain the ID or decode these three replies. It now buffers known
category replies separately from streams. This adjustment has synthetic
coverage only. No raw flows were saved during the experiment.

An earlier capture established the `fetch` family and command 56 for
`6.55`. Use a contentless WBXML root. An explicit open and close produced
service status 8 in the test mailbox. With the contentless element the
direct provider received status 0 and 12 entries, including the red test
label and excluding the blue one. Each `6.56` record contained ID `0.9`,
name `6.57`, color `6.29` and an integer `43.59` of unknown meaning.

With approval the provider submitted one red test category directly.
The successful `26.22` reply contained the list as repeated `5.12`
records, with the same child fields as the fetch. A fresh `6.55`
matched its new ID, name and color exactly once and preserved all
previous ID, name and color triples. Separate CLI and stdio MCP
sessions each read 13 entries. No messages were edited. The create
dispatch, duplicate handling, access gates and uncertain outcomes were
exercised with [synthetic peers](../tests/test_categories.py). The full
suite passed 311 tests and the protocol map check passed.

The master list is independent of message assignment (`26.16`).
The subsequent deletion experiment above verified removal from the list.

## 2026-12-15 · Calendar startup and week navigation

Outlook for Mac 16.115.3. Question was
whether changing weeks on the default calendar causes a bounded Hx read.
The first Outlook-only run saw no fresh connection. With permission,
quit and reopened once in Calendar. [calendar_shape.py](calendar_shape.py)
observed both Hx paths on the three Exchange hosts. No raw recording,
event interaction, synthetic invitation or direct service replay.

**Live control.** Two startup BeginSync requests (sync, 6, `0.44`) each
had a correlated status-zero `0.44` reply. Each also had one unmatched
frame, excluded from the analysis. After startup traffic settled, verified
the date headers for eight future and four past weeks spanning four
months. Outlook displayed differing numbers of event controls without a
new recorded request during those changes. Returned to Today, switched
back to Mail, rechecked Calendar and left Inbox selected. A `26.10`
fetch occurred around the return to Mail. No `91.17` appeared. This fits
a locally populated view. The run cannot exclude another host, skipped
operation or prior fetch. Three startup requests had undecoded replies.

**Structural match.** macOS denied access to newer Osa logs. Using the
saved schema, collapse repeated full paths in first-seen order inside
BeginSync. Both requests matched the depth sequence of 51 paths in 16
saved requests and both replies matched 69 paths in 14 saved replies.
The [candidate tags](PROTOCOL.md#calendar-discovery) place calendar
options and a watermark alongside mail settings. The two live calendar
batches carried watermark and control fields without event rows. One
saved GetNotification shape contained CalendarNotificationBatch with
UpdatedFolder. Saved Calendar collection metadata, event suggestions
and empty EventResultSet containers provide no verified event listing.

**Independent offline check.** An earlier capture contained 15 correlated
status-zero fetches (20338, `91.17`) on the alternate Hx service path.
The address in every response matched the request. One distinct target
was observed and it differed from the default address. Interpreted as
100 ns ticks from year 1, the bounds form 15 consecutive first-of-month
windows (eight 31-day, six 30-day, one 28-day). All 443 repeated records
had positive duration and overlapped their request window. Record text
fields `6.59` and `7.15` occurred 443 times, `7.16` occurred 412 times.
Their meanings, recurrence expansion, identifiers and completeness
remain unknown. These counts include potential repeats across windows.

**Checks and next experiment.** All 302 workspace tests passed including
five synthetic [diagnostic tests](../tests/test_calendar_shape.py). The
Hx map remains at 22 provider commands and 30 tool requirements. Next,
with separate authorization, observe initial sync in a clean test profile
with a known one-off event and a recurring series with one exception.
Compare independently known times and occurrence counts to primary
calendar data, then look for a stable ID and a subsequent delta. Keep
production capabilities unchanged until verified.

## 2026-12-15 · Bounded read performance and calendar filters

Read-only testing through a fresh stdio MCP connection found that a
successful initialization with no device number was repeated per detail.
The read path now tracks successful initialization separately inside one
operation. The existing initialization and policy checks are unchanged.
Five fresh reads used two independent connections and five correlated
detail requests. Elapsed time in one run went from 10.24 s to 3.45 s.
All five read states were unchanged on an independent live check.

Search previews differed from 18 of 20 folder previews despite matching
header, body and modification markers. After the change all five sampled
cached bodies survived the same search. A repeated short window returned
the same IDs in 21 ms. A two-page all-folder date query and independent
Inbox and Archive queries returned no results before local midnight.
These timings reflect one mailbox and variable service latency.

The 297 workspace tests and 294 public tests passed. A fresh packaged MCP
connection verified the new defaults and unchanged folder scopes. Next
check long searches that cross the five-page budget and resume while
new mail arrives. Folder windows and server search remain partial.

## 2026-12-15 · Native reply status and verified Sent Items text

The CLI and MCP now decode MessageHeader `1.19` on the original message.
One live initialization failed correlation checking and was rejected. Later
targeted reads of the authorized test pair succeeded. The sent detail had
no usable InReplyToId matching the original key. The child's 27-byte index
did extend the original 22-byte index by exactly one level in the same
conversation. The native flags were true on the original and false on
the sent copy.

The live MCP bridge verified the direct link and expected sent body via
Inbox search and via local-only search. Ignoring the recent match in memory
also verified recovery by one scoped Sent Items subject search followed
by index verification. This simulates a missing recent result. An actual
old thread with several branches remains to be tested. No new messages
were sent. All 286 workspace and 283 public tests passed, along with the
Hx map checks and an isolated packaged MCP connection.

## 2026-12-15 · Outlook for Mac reply indicator and thread expansion

Controlled test with one marked inbound message and a single Outlook
reply to the user's second address. A short [conversation diagnostic](conversation_shape.py)
recorded tag counts, temporary aliases and selected header booleans.
Outlook's existing Osa schema places IsRepliedMail after HasAttachment.
The experiment supports mapping **MessageHeader `1.19` to IsRepliedMail**.

| Observation | Result |
| --- | --- |
| Independent detail fetch before opening the message | Original `1.19=0` |
| Open the message and compose a draft | Original still `1.19=0` in a fresh fetch. Draft notification had `1.23=1`. |
| Send the reply once | Outlook showed Replied. Notification `4.28` set the original's `1.19=1`. Child had `1.19=0` and `1.23=0`. |
| Immediate Outlook refresh | Two separate `13.31` requests, each keyed by `18.10/21.27`, matched the parent and child. Both returned status 0. |
| Expand in Inbox, select original, select Sent copy | Both messages were displayed. No additional Hx requests were observed during those actions. Both had already been fetched. |
| Search in Outlook for the marker | `32.36` returned both item IDs with the same `21.39` and different `1.19` values. Summary indices were absent. |
| Independent live Hx checks after stopping capture | A fresh Inbox `0.44` window included `1.19=1`, conversation ID and index. A subject search returned two results without indices. Both detail fetches supplied indices, matching the direct parent. The sent copy had the expected text and sole recipient. |

An Hx search restricted to the marker plus `conversationid:"…"` returned
zero hits for both base64 and hex encodings of the real `21.39` bytes.
Random controls also returned zero, while the marker alone returned two.
These filters did not demonstrate lookup by ID. A dedicated operation
and behavior for uncached conversations remain unresolved. `1.20` stayed
zero throughout, so the suspected forward flag remains unverified.
A reply flag alone says nothing about delivery or later unanswered mail.

All 280 synthetic tests passed, including fragmented gzip frames, scoped
host filtering, original addon behavior and redaction. Next experiment
is to expand an authorized older thread with a known uncached child,
watch for a request keyed by conversation or message ID and compare
against an independent read. Avoid clearing a real profile to force a miss.

## 2026-12-15 · Inbox reply context

Version 0.2.2 uses existing folder enumeration and conversation references.
Live MCP Inbox list and search results check the same account's Sent Items
window and cached history. Summary headers now retain digests of the index
and parent when available. A matching index relationship is required for
a direct reply. A later sent message may belong to a different branch.
No match leaves reply status unknown.

All 277 synthetic tests passed in both checkouts, including a follow-up
after a reply, partial search pages, cross-account isolation, cached results,
stale windows and reading the linked sent body. The packaged MCP advertised
both defaults. The public archive matched the build and Homebrew and the
update checker recognized it. No live mailbox was queried for this change.

Next live check, with authorization, is to compare one known conversation
with a sent reply and a later inbound follow-up against Outlook. Inspect
the availability of conversation IDs and indices on each summary type.

## 2026-12-15 · CLI and MCP sync status

Version 0.2.1 reports complete bodies for each last confirmed window
separately from history batches. The CLI and MCP use the same local report.
No Hx commands or search rules changed. All 271 tests passed in both
checkouts. The packaged build exposed 41 tools. Paired CLI and MCP status
reads agreed on the active worker's local counters. No live mail queries
were issued for the comparison. The anonymous download matched the built
archive and both update checks detected 0.2.1.

Counts can fall after refresh. A next experiment with synthetic data is to
track which record changes invalidate previously complete bodies during
repeated window refreshes and history scans.

## 2026-12-15 · Background sync and cache-first MCP reads

Version 0.2.0 reuses the existing push stream, window reads, history
search and attachment transfers. No new Hx commands. The 268-test suite
covered setup, named profiles, cancellation, startup failure, history
catch-up, folder errors, cache age, scope and mixed read batches.
The isolated public build loaded all 41 tools, including the three sync
tools. A temporary LaunchAgent ran the packaged command with an empty
profile and was unloaded. Homebrew and the older update checker both
recognized 0.2.0. No live mailbox was used for this release.

Next live check, with authorization, is to configure an Inbox, wait for
streaming, compare a newly delivered message against a fresh server read,
check the cache hit in a second app, then repeat after sleep and login.

## 2026-12-15 · Mailbox permission review

The new permissions command and MCP tool use local settings. No Hx
operation changed. The 255-test suite covered setup, cross-app access,
independent mailboxes, cancellation and revocation on an open connection.
Homebrew detected revision 1, installed the public formula from an untapped
state and passed its tests. A fresh stdio session using temporary app
settings listed the new tool and rejected an agent-supplied send permission.
The remaining manual check is to request a change from Claude Desktop,
approve it in Terminal and verify the same mailbox in a second app.

## 2026-12-15 · Multi-account MCP

Synthetic MCP tests covered discovery before login, concurrent requests
for different profiles, permission limits, disconnect, wrong-mailbox draft
rejection and a cancelled send. No wire operations changed. The next
manual check is macOS Terminal handoff and login in a desktop host.

## 2026-12-15 · First-run setup

Synthetic CLI tests exercised first sign-in, the interactive Outlook client
ID default, explicit IDs, saved profile reuse, registration, permissions,
download defaults, skipped setup and cancellation in temporary user directories.
No Hx commands changed. Live sign-in and tool discovery in a restarted
desktop app still need a fresh-install check.

## CLI decoder checks

The first sample has six `13.31` replies with seven records. Five distinct
`13.34/21.27` keys remain after repeated updates. The CLI retains a hash of
each key. Six of seven records matched the existing offline snapshot by
received time, subject and sender. None established Inbox membership.
The matching `13.31` requests already contained item references under
`18.10/21.27`. They do not show how to enumerate a folder from a new session.

In these replies all 285 values using token `c1` contain a variable-width
byte count, UTF-8 bytes and a terminating zero. The message decoder checks
both the length and terminator. The older diagnostic walker below only
skips to the terminator. The CLI treats `0.52` as preview text. It accepts
HTML from `18.57/30.22/2.29` when the detail key agrees with the summary.
A later reply without HTML can reuse the earlier body when the key, subject,
preview and nonzero `30.22/30.30` marker agree. The marker's meaning is
provisional. This yields two bodies and three previews without bodies.

In all four outbound `2.6` samples the subject and body fields could be
re-encoded byte for byte using an inline string for `0.51` and length-prefixed
HTML for `0.37`. The CLI's local preview contains just those two fields under
`2.11`. The diagnostic logs have no verified new-item state, Drafts folder
binding or create acknowledgment. A useful next fixture would show a
synthetic mailbox's initial Inbox enumeration and a recipient-free draft
creation followed by an edit of the same draft. Preserve consistent
placeholder IDs across request and reply, with no authentication data.

Run the offline summary on a local capture with mitmdump. The addon prints
aggregate counters by default. It does not write to the mail database, decode
mail fields, use credentials or make requests to Exchange.

```sh
mitmdump -q -n -r captures/example.flows -s capture/hx_summary.py
```

The first December 14 sample contains 94 completed service-channel exchanges
with a MacOutlook user agent and HTTP 200 responses. The user agent is
evidence about the client, not proof of which process produced the traffic.

## Second sample · outlook.flows

The two-minute sample contained 31 distinct Outlook service-channel attempts.
The 30 that returned HTTP 200 had 26 parseable responses and four empty
responses. Two empty responses also triggered an error callback. The
remaining fetch failed without a response. Counting callbacks separately
previously inflated the total to 33.

| Request family | HTTP 200 | Flow errors | Body root tags (page.tag) |
| --- | ---: | ---: | --- |
| fetch | 22 | 1 | 26.10, 31.20, 134.7, 6.55, 10.38 |
| sync | 6 | 2 | 0.44, 224.59 |
| search | 2 | 0 | 18.58, 8.51 |

All four empty responses correspond to 0.44. The larger 0.44 requests
recur approximately once a minute. Only the two 224.59 exchanges
contain parseable sync replies. No request family
identifies a draft, send, move or deletion unambiguously. Most of the
file size comes from unrelated binary downloads. The earlier sample's
2.34 file-transfer shape did not recur in the second capture.

### What the request and response bodies show

| Order | Evidence | Interpretation |
| --- | --- | --- |
| 1 | Outlook prompt context reports `DraftNew` with no item ID | A new message was being composed |
| 2 | Hx 8.51 contains `outlookmac.people.compose` and the response has five person records | Compose recipient lookup |
| 3 | Three MailTips requests with recipient lists | Recipient checks, insufficient to establish delivery |
| 4 | Three `Edit` hints, one with an item ID | Possible saved draft, no direct link to an earlier draft or save acknowledgment |
| 5 | Hx 10.38 returns paired HTML and plain text alongside settings | Consistent with a configuration fetch, not proof of sending |

Of the 18 completed 26.10 fetches, two returned JPEGs and 16 contained
image-not-found errors. The Hx request documents show no recognizable
message text, recipient-plus-body payload or source/destination folder pair
for a write. The two late 224.59 syncs share account-related fields and
are insufficient to identify a move or deletion.
No write operation is verified. Absence of a recognizable payload cannot
establish that the user did not perform the action.

The local report in `captures/outlook-timeline.json` separates Hx events
from view hints in Outlook prompt requests. It records only whether an
item ID is present. No actual ID, mail text or address is emitted.
Regenerate the same data on stdout with

```sh
HX_TIMELINE=1 mitmdump -q -n -r captures/outlook.flows -s capture/hx_summary.py
```

The decoder recognizes a fixed set of labels in the first document's
255.5/255.8 field. It reports any other value as unknown. These labels
describe broad request families. Even a successful HTTP response cannot
establish which user action caused the request or whether it succeeded.

## Live draft test · December 14, 2026

Two diagnostic segments cover this run. Request numbering restarts when
mitmproxy reloads the addon. Only synthetic marker matches, structural metadata and counters were saved.

| Order | Segment / request | Evidence |
| --- | --- | --- |
| 1 | First / 15 and 16 | Hx fetch replies carried draft 002's subject and body markers. |
| 2 | Second / 3 and 4 | Both long-lived 0.44 sync responses started streaming. |
| 3 | Second / 7 | Outbound 2.6 carried draft 003's two markers, and the matching response returned HTTP 200. Exchange recorded draft creation in the same second. |
| 4 | Second / 8 | Outbound 2.6 also carried the earlier 002 markers. This shape alone cannot distinguish a create from an update. |
| 5 | Second / 16 | Inbound 13.32 carried both drafts' subject and body markers. |

The independent read-only Exchange check verified the exact
003 subject, body marker, and absence of recipients. The user confirmed the
draft appeared on their phone.

| Direction | Subject marker paths | Body marker path |
| --- | --- | --- |
| Outbound sync | `2.6/2.11/0.51` | `2.6/2.11/0.37` |
| Inbound sync | `13.32/13.34/0.51`, `13.32/13.34/17.6` | `13.32/13.34/0.52` |
| Inbound fetch | `9.56/0.49/0.51`, `9.56/0.49/17.6` | `9.56/0.49/0.52` |

A short body marker could appear in a preview. These observations do not
establish a complete write schema or the semantics of either subject field.
Repeated 60-second errors preceded the switch to streaming 0.44 responses.
Sync resumed after that change, but this trial cannot establish the cause.
No send operation was tested in that draft run.

## Self-send, read, folder creation and move · December 14, 2026

There were 47 Hx requests and one other mail
request. All 48 had HTTP 200 responses or stream starts, including two
long-lived Hx streams. A separate read-only check verified server state.

**Verified outcome.** Exchange had one subject and body marker match in
Test Folder, marked read. Its Internet Message ID matched the sent copy.
No exact subject match remained in Inbox. Test Folder contained one item
and zero unread items. The verification did not send, move or mark any mail.

| Order | Request and root tag | Evidence and interpretation |
| --- | --- | --- |
| 1 | 19, 21 · `8.51` | Subject marker only, in searches. These would be false positives for sending. |
| 2 | 25 · `2.6` | Both markers in the same fields as the earlier draft sync. Likely autosave. |
| 3 | 38 · `2.6`, 39 · `1.62` | 38 carried both markers and additional fields. 39 followed immediately and its response coincided with the server’s sent time. Best candidate for submission, distinct from the content update. |
| 4 | 41 · `13.31` | Both markers returned at the server's received time. The body marker appeared twice. |
| 5 | 42 · `13.31`, 43 · `2.28` | Both markers returned again. A small change request followed. Its timing is consistent with marking read, but the value was not logged. |
| 6 | 44 · `2.19`, 45 · `40.53` | Exchange recorded folder creation at this step. The repeated element count in 45 increased by one relative to request 17. Strong evidence for folder creation followed by hierarchy sync. |
| 7 | 46 · `4.45` | Likely move. Its structure contains an outer reference and a nested reference. The diagnostic did not store the referenced IDs. |
| 8 | 47, 48 · `13.31` | Both replies contained both markers. Exchange recorded the received item's last modification during this interval. That timestamp alone does not identify which change occurred. |

**Structural differences.** Requests 25 and 38 carried subject and body
markers at `2.6/2.11/0.51` and `2.6/2.11/0.37`. Only 38 included the
`1.53` subtree under `2.11`, with children `0.36`, `0.59` and `0.8`.
This is a candidate recipient structure. The additional `14.43`–`14.45`
fields also appeared on an earlier request without either marker.

All four matching replies contained the subject under
`13.31/18.56/13.34/{0.51,17.6}` and body marker under
`13.31/18.56/13.34/0.52`. Only 41 also carried the body marker at
`13.31/18.56/18.57/30.22/2.29`. A short marker does not distinguish a
preview from a full body. A single self-send also cannot distinguish the
sent and received copies from the marker text alone.

These are candidate operation mappings, not a verified write schema.
The diagnostic kept tag counts and marker locations without raw payloads,
addresses, item IDs, folder IDs or state values. Isolating read/unread
changes and moving a previously delivered item between existing folders
would help test the two least certain mappings without another send.

## Working hypothesis

Both directions contain two [WBXML](https://www.w3.org/TR/wbxml/)-like
documents. The walker checks both start markers and closes each root at
an independently predicted boundary. Offsets below refer to the HTTP body
after content decoding. Both recordings support these offsets for the
nonempty, completed exchanges.

| Direction | First document offset | Bytes following second document |
| --- | ---: | ---: |
| Request | 32 | 18 |
| Response | 12 | 0 |

In each case, the four bytes 12 bytes before the first document, read as a
little-endian integer, predict the distance to the second document.
Both documents begin with the bytes `03 01 6a 00`. For this sample, skipping
a NUL-terminated value after token `c1` and a variable-width integer after
`c2` yields consistent boundaries for all 376 documents. These interpretations
remain provisional. The script reports unfamiliar layouts instead of assuming
that the same offsets hold across releases or other types of traffic.

Structural agreement alone doesn't identify a mailbox operation. The live
marker test above provides evidence for individual fields but leaves the
remaining sync semantics unverified. Keep raw captures private.

## Draft correlation diagnostic (schema 2)

The Outlook-only diagnostic in `capture/draft_check.py` writes a private JSONL
file in `captures/`. Its time limit is 20 minutes. Use one report per analysis.
The report excludes HTTP headers, account credentials, request URLs, raw
identifiers, raw sync values and message text. It retains known test-marker
labels, document layout, numeric tag paths, positions in batches, field
types, encoded lengths and keyed aliases for selected fields in Hx messages.
A new random key is held in memory per addon load. Aliases are comparable
within the same segment only. A matching alias establishes byte equality,
not what the value means or whether the server persisted a change.

The test uses subject `HX_DRAFT_TEST_004` with no recipients. Save with body
`HX_BODY_004_A`, wait for a reply, then reopen and replace the body with
`HX_BODY_004_B`. Do not send. Look for the same item in Drafts after a sync.
A restart can resume a cached session without enumerating Inbox.

Run `.venv/bin/python capture/hx_trace.py captures/REPORT.jsonl` with the
actual report filename. Each row shows the request number, marker names,
item group, HTTP status, matching reply tags and later readbacks that
matched both the ID and the markers on the same record. A subject-only
match says nothing about the body. Streamed replies are forwarded immediately.
The diagnostic inspects at most 2 MiB at stream end. It handles single
frames and looks for complete, recognized documents inside a longer stream.
A stream start alone gives no evidence about its payload. The diagnostic
caps selected fields at 4096 per document and reports omissions.

## December 14 follow-up tests

The three JSONL segments use independent keys. All comparisons below
are within a single segment. The only scalar retained directly in the
last run was the small folder class at `13.34/1.21/0.8`.

### Draft lifecycle

In `hx-check-example.jsonl`, response 11 first returned the same
item alias at `2.6/21.45` and `2.6/21.33`. Its request had no valued item
reference or subject marker. Subsequent requests 18 and 20 included the
subject and that alias at `2.6/2.11/21.27`. The first exchange is a candidate
for allocating the draft. The subject-bearing saves were already updates.

Requests 21, 23 and 26 carried body A. Fetch 27 matched the same item,
subject and A in both the preview and HTML. Request 40 changed the body
to B, and fetch 41 returned B for the same item. The Drafts count stayed
at three during the edit. There was no send. These observations do not
establish a complete standalone draft creation request.

### Move and folder checks

In `hx-folders-example.jsonl` searches 17 and 25 returned the
received and sent copies of the earlier self-test with separate item IDs.
Request 28 carried the received item at `4.45/21.27` and destination folder
at `4.45/4.42/21.27`. Fetch 29 returned the same item and new parent.
Test Folder search 35 independently matched the new parent and item.
The Sent copy stayed in Sent. Drafts search 43 returned body B.

In `hx-classes-example.jsonl`, each folder-scoped search reference
at `32.36/32.37/21.38` matched every returned parent at `13.34/1.21/21.27`.
The summary records were under `32.36/32.38/32.39/20.54/13.34`.

| Request | Outlook search scope | Matched records | Folder class |
|---|---|---:|---:|
| 13 | Test Folder | 1 | 8 |
| 33 | Sent | 1 | 3 |
| 36 | Drafts | 1 | 2 |
| 45 | Inbox | 6 | 1 |

The CLI classifies 1, 2 and 3 only when a parent reference is present.
It leaves 8 unclassified because the number alone cannot identify a custom
folder. A separate bounded test passed search documents directly to the
decoder through a pipe, caching six Inbox previews and one matching draft
preview in SQLite. No raw flow file was created. This was a point-in-time
sample from Outlook. A standalone Hx client still needs an independently
verified way to start a mailbox session and request fresh results.

## Attachment checks · December 14

The earlier capture contained 269 file chunks for 264 distinct transfer
IDs. Five transfers required two chunks. All 264 reconstructed cleanly
(about 67 MiB in total), but none of those IDs appeared on the five
message records in that capture. File contents alone cannot establish which
message they belong to.

The following observations come from two messages sent through Outlook
for Mac to the signed-in user's own address. The CLI read the resulting
Hx data from SQLite after Outlook and the diagnostic had stopped.

| Report | Observation |
|---|---|
| `hx-attachment-example.jsonl` | Request 23 was followed by a sent copy and an Inbox copy. Transfer 27 matched the latter. The test file contained 71 bytes. Its message metadata reported 289. The initial importer rejected this size difference, so the snapshot retains metadata only for this attachment. |
| `hx-pair-example.jsonl` | Request 30 referred to the draft and two attachment IDs. Both matched Sent fetch 31. Transfer 33 returned two different IDs. Both matched the received copy in fetch 48. The two 76-byte files had distinct contents and metadata sizes of 278 each. |
| Same paired test | Request 47 moved the received item into Test Folder. Request 49 targeted the same item and its original Inbox reference from search 43. Outlook confirmed the return to Inbox. The last captured full fetch was in Test Folder, so the local folder label was reconciled using the confirmed return move. |

The decoder treats `13.31/18.56/18.57/0.35` as a repeated attachment record
only when the enclosing detail ID matches the message ID. It joins each
attachment to `2.34/0.35` on the complete `21.27` reference. The cache uses
a SHA-256 digest of this reference. It never joins on name or size.

In a transfer record, `3.35` is total length, `3.5` is the offset,
`25.57` is chunk length and `0.37` is binary content. The same `3.35` tag
inside message metadata is a reported size and can differ. The importer
accepts identical retries and rejects gaps, overlaps, inconsistent totals,
conflicting duplicate ranges and incomplete transfers. It supports up to
150 MiB per file and 32 MiB per application document.

The CLI and Python library exported both test files byte for byte. Each
file was also read in three JSON pages of up to 29 bytes and compared with
the corresponding original. The Sent message rejected the Inbox attachment
IDs. These tests cover decoding, caching and retrieval. Sending and moving
were performed in Outlook, and CLI submission and move requests remain
unverified.

## Application client checks

The comparison used only mail application documents from the first sample
in memory. The encoder was given the reference and option fields from each
matching input. No HTTP request was made. Counters below refer to entire
application documents with the same bytes, excluding service envelopes.

| Operation | Matching documents | Limits |
| --- | ---: | --- |
| Message fetch `13.31` | 2 | One item with both prior body markers zero. The two strings and nine 16-byte properties are inputs. |
| Move `4.45` | 2 | Source item, nested destination parent and `42.57` zero. Both replies had only the root element. |
| Attachment fetch `2.34` | 49 | Whole files in groups of up to five. |
| Attachment ranges `2.34/34.11` | 8 | Whole files with ranges or ranges alone. |

A local peer checked both generated single-item reads against the matching
requests, then returned the recorded responses. Both produced a body and a
parent ID in a temporary account cache. Move tests used synthetic readbacks
for the old, new and unexpected parent cases. Confirmation requires the
original item and the exact requested parent. Folder class alone is ambiguous.

For `2.6`, the candidate new composition and update have the same tag paths
and multiplicities as requests 11 and 21 in the redacted draft check.
The redacted data cannot establish byte equality. In particular, the empty
fields, numeric controls and time sentinel for new compositions are
provisional. The acknowledgement parser accepted four earlier `2.6`
responses with matching item references and zero-valued ID types. The two-step
blank allocation and recipient-free update have only been exercised with
a synthetic peer. An acknowledgement is insufficient to confirm the draft.
The client also checks the returned ID, Drafts parent, subject and decoded
body. It never calls the candidate submission operation.

The application channel, new-session folder discovery, actual submission
and attachment upload still need independent verification. Local hashes
cannot be used as wire references. The library does not replay credentials,
request envelopes or diagnostic aliases.

## Multi-message operations

The CLI and MCP process a selection in order in one session. The samples
establish single-message operations for these commands. Native multi-message
support remains unverified. The attachment groups in `2.34` use a different
operation and do not establish support for grouped mail edits.

Each live body read or edit preview uses a `13.31` fetch per available ID.
Each changed move or read state uses a fetch, one `4.45` or `2.28` request
and a verification fetch. Already satisfied moves and read states need the
first fetch only. Flag and category changes use a fetch followed by one
`2.32` or `26.16` request. Their responses only confirm acknowledgement.
These counts exclude session setup. An ambiguous write stops the selection.

## Frame and conversation checks

In the first sample all 94 service requests used a length-prefixed start
marker and a length-prefixed end marker. Replies used neither. Inside the
markers, the three little-endian 32-bit header fields equal the envelope
length, the application document length, and their sum. The two documents
begin immediately after this 12-byte header. The first has root `255.5`.

`exchange_mail.hx_frames` decoded and reassembled the framing around the
original documents for all 94 requests and all 94 replies byte for byte.
This is an offline framing check. It does not generate session envelopes
or establish that a service operation succeeded. The snapshot importer
uses the same length checks on completed single-frame responses.

The [hxprobe write-up](https://securized.dev/hxstore-reverse-engineering/)
describes the ordered XML header fields in Outlook's Osa logs.
The position of the conversation field agrees with `21.39`, which matched
across the sent and received copies in the paired test. The sent and
modification timestamp candidates `2.51` and `0.54` had equal values in
the summary and detail sections in all seven original message records.
The CLI hashes the conversation reference and converts the two timestamps
to UTC. A thread listing shows only the copies in the selected account cache.

To compare local XML element names with the recorded tag structure, run
`.venv/bin/python capture/osa_schema.py --choose` and choose the Main Profile
Osa directory. The helper only accepts that directory. It samples up to
5,000 recent files in OutlookServiceApiLogs_* subdirectories, aggregates up
to 512 XML shapes and writes a private `captures/osa-schema.json`. It
discards text, namespaces, attributes and filenames. The report can be
incomplete if the logs have rotated, are malformed or require access.

## Matching single replies

In the first sample the envelope fields `255.6`, `255.7`, `255.8`, `255.13`,
`255.15` and `255.37` matched in each of 94 request/reply pairs.
Field `255.8` is an operation family. Only `255.15` had 94 distinct
values. Matching all six accepted every observed pair and rejected the
93 deliberately incorrect pairings made by shifting requests by one.

The application channel rejects duplicate, missing and incorrectly typed
correlation fields. It also requires the session to report a successful
service status. The capture importer uses correlation to reject mismatched
mail responses before writing SQLite. It still treats imported data as
historical. These checks apply to completed single replies, not long-lived
sync streams.

## Osa field-name cross-check

The local schema report grouped 556 XML files into 109 shapes. The 231
requests and 290 responses include unrelated background operations.
Another 35 records contain only logging information. The report contains
element names and depths, so it can confirm structure but cannot supply
a new authenticated session or specific unredacted scalar values.

| Application root | Osa operation | Observed application fields |
| --- | --- | --- |
| `2.6` | SaveDraft | `2.11` MessageDraft, `1.53` ToOnly, `14.43` through `14.45` ToCleared, CcCleared and BccCleared |
| `1.62` | SendMessage | `0.42` MessageDraftToSend, repeated `21.43` ImmAttachmentId, `56.5` FailOnAttachmentsConflict |
| `2.28` | MarkMessageRead | `21.27` ImmId, `2.29` Value |
| `4.45` | MoveMessage | `21.27` ImmId, `4.42` ToView |
| `0.34` | CreateAttachmentDraft | `21.33` ImmMessageId and `0.35` Attachment containing Name, Body, Inline, ContentId and ContentType |
| `0.41` | DeleteAttachmentDraft | `21.33` ImmMessageId, `21.43` ImmAttachmentId |
| `4.28` | Notification batch | `1.25/1.28/1.43` UpdatedFolder, `1.32` and `1.42` message header layouts |

The generated tag paths and counts matched four attachment uploads,
one removal, two read changes and two moves across the attachment tests.
The two-file SendMessage and its preceding recipient update also matched
the redacted shapes. This does not establish byte equality for these
writes. The attachment ContentId, recipient address type and send timestamp
are still candidate encodings.

The nested `0.8` values under the draft response ID objects are Type
fields. They cannot establish service success. The readback checks remain
necessary. The MessageHeader field `1.7` is UnReadCount. MessageData
`1.51` is Read and `2.58` is Draft. A complete detail record takes precedence
over the corresponding header. MessageData `1.52/0.58` is a To email address.
The tests deliberately reject unrecognized detail children on self-send,
including any additional recipient collections. No live submission was made.


## File batches and message revisions

A second offline check used application documents from all 57 paired file
exchanges. Given the original file references, offsets and requested sizes,
the encoder reproduced all 57 application requests byte for byte. The
receiver accepted 269 chunks and assembled 264 complete files totaling
about 67 MiB. This checks the serializer and receiver. The client's own
choice of group sizes is a heuristic. It uses the reported sizes to target
5 MiB and limits each group to five files. It uses returned totals for
continuation requests and rejects replies outside the requested range.
File data and references stayed in the local process pipeline.

Osa MessageHeader places ChangeKey and MessageBodyChangeKey immediately
before ClientMessageId and UnReadCount. The corresponding numeric candidates
are `1.6` and `17.54`. Both were nonzero on all seven message records in the
first sample. Both changed on each of the two repeated records. The second
field differed from `30.22/30.30` on all seven, so the decoder treats these
as separate values. The session cache hashes both markers with the
modification timestamp. An unchanged summary can reuse text only. Explicit
detail replies never inherit an old body, even with matching markers.
Cross-session reuse and invalidation were tested with synthetic replies.

## Session startup evidence

All 16 BeginSync requests counted in the Osa report include an
ImmFolderId, MessageCount, BottomWatermarkTimestamp and a Watermark with
SessionId and Counter fields. The shape report omits values, so presence
alone cannot distinguish an initial placeholder from a populated value.
It does not establish how to discover the Inbox in a new session. A
successful login does not verify fresh service envelopes, status handling
or the initial mailbox response. The test provider in the suite only
exercises the caller side of that boundary.

## Historical live provider trial · December 14, 2026

The original transport trial included a captured application request with
new request identifiers. A later trial by the local agent reported fresh
enumeration and a full message read with Outlook closed. The local cache corroborated the listing and body read. These observations cannot establish application approval,
policy enforcement, or connectivity after subsequent changes.

The original implementation acknowledged settings without checking whether
the client could enforce them. The reviewed provider rejects unsupported
policy challenges. It uses the CLI user agent and accepts a saved or
explicitly supplied application ID. The old standalone transport was retired.

The mailbox decoder reads native enumeration records directly from the
complete `0.44/19.10/19.11/0.49` path. It uses the shared bounded WBXML
parser and checks the containing collection even when no rows are present.
It no longer wraps arbitrary record fragments in a synthetic response.
Session setup and mailbox requests validate reply correlation, service
status and operation before using reply data. See the
[review and handoff](HX-REVIEW.md) for test coverage and remaining work.

## Device-policy observations · December 14, 2026

The service returned both a challenge and a direct success during
separate session tests. A successful service response verifies connectivity
only. It cannot demonstrate local policy enforcement or authorization for
a particular deployment. The earlier review describes an intermediate
implementation. No session values or enrollment records are published.

## Provider capability work · December 14, 2026

Pagination. The `20.8` MessageCount field (`1.24`) is honored up to the
folder's whole window: requests for 25, 50 and 100 rows returned 25, 42
and 42 records respectively, so one request carries the complete recent
view of the addressed folder. The other `20.8` fields (`71.58`, `8.62`,
`33.16`) did not change the result set, and no continuation cursor exists
in the reply — the tail fields (`0.45/4.57`, `19.7`, `9.16`, `20.18`)
stayed constant across page sizes. The provider therefore requests the
full window (limit 60) and the CLI's offset gate follows the same number:
`inbox --limit 40` and `--offset 30` return live rows where the old
25-item window reported `hx_page_unavailable`.

Early folder discovery, superseded by [GetFolder](#folder-mapping).
BeginSync addresses a folder by its ImmFolderId
(`21.44`). An empty reference is the default folder; a real folder key
enumerates that folder — verified by creating a draft, reading the
Drafts folder key from the fetch reply's `1.21/21.27` context
(`1.21/0.8` class 2), and enumerating that key (five draft records,
including the new one). Folder keys are opaque, embed the mailbox store
identifier and are stable across sessions. The provider learns Drafts
and Sent keys passively from any fetch, draft or submit reply, keeps
them in a provider-owned, account-scoped state file beside the saved
session, and includes those folders in every later initial sync. With
that, `folders` lists both Drafts and Inbox and the Drafts window is
ingested in the same initial batch. This early approach missed folders
that had never appeared in a fetch. GetFolder now returns the tree directly.

Drafts. Creation, independent readback, editing
(`edit-draft --expected-subject --expected-body`) and reopening in a new
process were verified live: a draft created in one invocation was listed
by `drafts`, read by `read`, edited once and re-read with the new subject
and body in a fresh session.

Moves. `move` in both directions (Drafts to Inbox and back) completed
with the destination confirmed by an independent listing in a new
session, the message absent from the source folder.

Read state. The command id for `2.28` MarkMessageRead is 18, found by a
live sweep after the captured exchanges proved the id is not derivable
from the root. `mark-read` and `mark-unread` were verified in both
directions with fresh-session readback of `is_read`.

Attachments. Command ids for `0.34` CreateAttachmentDraft (4) and
`0.41` DeleteAttachmentDraft (5) were found by the same sweep. The CLI
attach flow verified the reply shape, the byte-level download equality
and the attachment list before and after; `detach` removed the
attachment and the follow-up listing was empty.

Interrupted writes. Draft creation reserves its request id before the
first write. Repeating the identical command returned the same local id
with `previously_confirmed` and no second draft on the service. A
reservation left without a confirmed local id — the interrupted case —
blocks with `draft_unconfirmed` and creates nothing; the Drafts folder
showed no duplicate. The same one-attempt rule covers moves, read
states and attachments: each write posts once and is confirmed by
readback, so a timeout can never submit twice.

## Folder mapping

### Direct directory discovery · December 14, 2026

The installed Outlook Hx schema identifies GetFolder as operation `4.30`
and command 31. The signed-in provider sends an explicit empty ImmFolderId
element (`21.44`). Omitting that element failed. Both an explicit Inbox
reference and the empty selector returned the same directory in the
application reply. The CLI uses the empty selector so it needs no seed IDs,
prior sync position or message fetch. The usual correlation, status and
operation checks apply before decoding any folder.

Each `4.30/4.32` view carries an ID (`21.27`), name (`1.35`), class
(`0.8`), parent (`21.37`, empty for top-level entries), unread count
(`10.5`) and total count (`24.43`). Validate the entire set for missing
identifiers, duplicate keys and parent cycles. Keep wire keys private and
return hashed IDs and paths. A partial listing cannot prove deletion.

With Outlook and mitmproxy stopped, a new temporary database and no folder
references, the CLI returned unique names and IDs in 1.9 seconds.
Nested and empty folders appeared, and all historical mappings matched.
A new process opened a three-level empty path. The listing populated no
message rows. This test covers one primary mailbox. Separate mailboxes
and hidden folders may have different coverage.

The `40.53` count change observed earlier was an outgoing subscription list.
The subscription grew by one reference per folder creation. The new references matched the test IDs. An incoming
`4.28` announced a folder created by the CLI before the Mac sent the next
`40.53`. The repeat startup retained the same references. These are
subscription entries and should not be treated as a server inventory.

The live listener accepts NewFolder (`1.33`) and UpdatedFolder (`1.43`)
under the mail notification batch. It retains the folder ID across renames
and moves, updates the parent and caches named records. An isolated
listener learned a temporarily renamed empty test folder and the restored
name 2.60 and 2.84 seconds after the respective writer confirmations.
Message changes still require fresh window reads. The folder diagnostic
in `capture/hierarchy.py` keeps per-run aliases and fixed test markers only.

### Historical manual mapping

Search, sync and fetch responses can also supply parent references.
This is incomplete on its own. In a fresh test without GetFolder, the
initial window identified Inbox only. Twenty server-search pages with
317 distinct messages exposed seven parent IDs and no display names.
An individual parent failed reply validation. Direct folder listing
avoids issuing one message request per discovered parent.

The optional Outlook metadata importer pairs numbered current-folder
searches (`HX_FOLDER_CHECK_20000`, etc.) with a local manifest keyed by
the numeric suffix. Each manifest value has a `name`, optional parent slot
`parent`, and optional standard `role` (inbox, drafts, sentitems, archive).
Include Inbox and Drafts. The importer checks the selected account's
Drafts key and derives Inbox from the provider. Run
`.venv/bin/python -m capture.import_folders REPORT MANIFEST` with the
folder-only JSONL produced by `capture/folder_index.py` and the matching
private manifest. This replaces that account's manual mapping. Keep both
inputs in ignored local storage. The CLI and MCP use the resulting
directory without requiring Outlook or a proxy for ordinary queries.

## Live search and polling

Search returns ranked headers from the server, independent of BeginSync.
The client validates the echoed search and request IDs, application
status and page metadata before storing results. Folder-scoped hits must
match the requested parent. Consecutive calls preserve the two search IDs
and use a fresh per-request value. The client filters repeated local IDs
while advancing by the server's offset. A full page with a progressing
offset may have a false end flag, verified with a two-result subject query
and one-result pages. An extra empty page ends that search.

The December 14 test returned 1,990 distinct email summaries in a 2,000-item
Archive window. A separate MCP date search found mail from before 2026.
A folder refresh retrieved recent messages across multiple mapped folders.
These are observations from one primary mailbox. See the later push
checks below. Server-wide deletion reconciliation remains unverified.

## Sync and write checks · December 14, 2026

- An interrupted Archive search for one UTC day resumed from SQLite.
  Three pages yielded 135 distinct mail records and two skipped hits.
  This checked pagination and deduplication on a bounded sample.
- A root folder and a child were created over Hx and the child was renamed.
  Outlook displayed the resulting hierarchy independently. Folder create
  uses `2.19` with a returned folder reference. Rename uses `4.50`.
  A separate empty test folder was moved to Deleted Items in Outlook.
  This provided the request shape for the later CLI verification.
- On an approved test message, Outlook used `26.16` for adding and removing
  a category and `2.32` for flag changes. The test message was restored.
  CLI and MCP property writes validate a single acknowledgement. They
  have synthetic protocol tests and lack independent live readback.
- The native long-running request showed framed replies. The initial standalone
  HTTP/2 request received a valid bare BeginSync page and EOF. The worker
  treats that response as an unavailable subscription. A framed event
  triggers a fresh validated window read. The stream decoder has synthetic
  fragmentation, correlation and size checks. Later tests established push.
- With Outlook closed, the three-second Inbox poll observed a self-addressed
  message 7.1 seconds after invoking the guarded send routine and about
  1.8 seconds after the sent-copy confirmation. The count rose from 46 to
  47. This single observation includes the send preflight and server time.
  It does not measure server receipt time or guarantee a latency bound.
  A worker restart reused the checkpoint. The local MCP resource returned
  the journal cursor.
- A second self-send with Outlook closed used a subscribed stdio MCP client
  in cache mode. Timed from the submission request, the sent copy was
  confirmed at 3.406 seconds, the worker observed the Inbox row at 10.609
  seconds and the resource update reached the client at 10.897 seconds.
  The client used `list_changes` and `read_message` to match the new item.
  This measured a single polling run. No body fetch was needed for the match.


## Direct Hx push · December 14, 2026

The Outlook-only mitmproxy diagnostic in `capture/stream_shape.py` identified
`Connect: GET` on a POST. This header is separate from `Connection` and
from the HTTP method. With only the previous long-running headers, the
response was a single `application/httpsocket.wbxml.frame` followed by EOF.
Adding `Connect: GET` produced `application/httpsocket.wbxml` with repeated
length-delimited frames. No captured device, login or request values are
needed to open the stream.

1. The empty opening frame carries service success and changes `255.7`
   from 0 to 1. The decoder checks the other correlation fields.
2. A fully matching `0.44` reply establishes the subscription. Only after
   that reply can a `4.28` notification arrive with request number zero.
   Other mismatched IDs are rejected. Raw notifications are never accepted
   as authoritative mailbox records.
3. Sharing the listener session with fresh BeginSync reads yielded zero
   notifications in a read/unread test. A dedicated listener plus a separate
   window reader delivered both transitions. The worker reads the window
   on each signal, after subscribing and on reconnect.
4. A removal at `4.28/1.25/1.28/1.44/21.27` and paired `1.43` folder
   updates suggest a move. Confirm by checking the same immutable ID in
   the other known folder before changing the cached parent. Only matching
   rows are imported. A missing match remains a window exit.

Live checks used Outlook closed and mitmproxy stopped. An independent
stream received the self-test subject on the original connection 4.48
seconds after submission without an Inbox reread. A separate push-only
daemon run observed a new message in SQLite at 6.45 seconds and the
subscribed stdio MCP client matched it at 7.12 seconds. The immediate
send readback was inconclusive. A fresh read verified one sent copy and
one Inbox copy. No resend was attempted.

One further push-only connection delivered six changes with zero timed
polls. Read and unread transitions were verified in the journal. Moves
to Test Folder and Deleted Items each updated the cached parent, and both
returns to Inbox produced entry events. A fresh read verified the original
unread Inbox state. No permanent deletion was performed. Timings are
individual measurements, not ongoing delivery guarantees.

### Native unsent replies, 2026-12-14

Compared Outlook for Mac Reply and Reply All in a self-addressed thread.
The short-lived diagnostic in `capture/reply_shape.py` retained operation
shapes, small numeric controls and reference equality only. On creation
the parent immutable key occurs at both `2.6/21.29` and
`2.6/2.11/21.33`. The draft's own `21.27` starts empty. The outer
`2.12` was 2 for Reply and 1 for Reply All. The client supplies the
quoted text and sets `17.61` to 1. The subsequent native draft update
used the draft key and draft type 0.

The outgoing address groups are `1.53`, `1.54`, `1.55` (To, Cc, Bcc),
with the corresponding cleared indicators `14.43`–`14.45`. Readback
uses `1.52`, `1.54`, `1.55` and the address child `0.58`.
Recipient selection uses Reply-To (`2.56`) or From, with Sender
(`2.55`) as fallback. The combined participant collection is unsuitable
for deciding who should receive a reply.

With Outlook closed, both direct Hx draft types returned the original
conversation ID on fresh detail fetches. Each was opened in the original
conversation in Outlook for Mac with its intended attachment, editable body
and To address. The same request ID across MCP and CLI returned the same
draft. No SendMessage request was used. This verifies draft grouping,
not post-send threading on external mail clients.

### Reply formatting and parent checks

The native editor used Aptos 12 pt with Arial and Helvetica fallbacks.
Its quoted history used a reference-message container, horizontal rule,
bold address labels and a separate body. Direct Hx drafts now use these
structures. The plain-text reader represents the divider as the original
message separator so the content checks still compare the full quote.

The Osa MessageHeader field order places ConversationIndex_Substrate
immediately before ImmConversationId. Hx field `64.15` in this position
matched the [Microsoft conversation index layout](https://learn.microsoft.com/en-us/openspecs/exchange_server_protocols/ms-oxomsg/9e994fbb-b839-495f-84e3-2c8c02c7dd9b).
Native and CLI replies both extended the 22-byte root by exactly five
bytes. A reply to a later message preserved a 72-byte prefix exactly and
extended it to 77 bytes. The checks compare digests of the complete parent
index and the child index minus the last five bytes, in addition to the
conversation ID and available thread ID. They establish the unsent draft's
position in Outlook. External mail headers after submission remain untested.

## Recoverable folder deletion · December 15, 2026

Outlook moved one empty custom folder to Deleted Items using sync command
17, root `2.26`, with the folder reference at `1.21/21.27` and `2.27=1`.
The response contained only the empty `2.26` root after service success.
This is the only variant exposed by the client.

The CLI used fresh GetFolder views to identify the custom folder (class 0)
and the unique top-level Deleted Items folder (class 4). It sent one write,
checked the response, and required the same folder ID under that parent in
another GetFolder reply. A separate live session confirmed the new parent.
The live test used a newly created empty folder. Nonempty trees, localized
destinations and ambiguous outcomes have synthetic coverage only. No
automatic retries, permanent deletion or per-message changes are involved.

## Batch deletion checks · December 15, 2026

The delete tools compose existing operations. GetFolder identifies the
unique top-level class 4 destination. Each selected email uses a verified
`4.45` move and each selected folder uses one `2.26` request. A folder
readback doubles as the tree for checking the next target. No new command
number or native multi-item request was inferred.

Synthetic tests exercise folder overlap, duplicate destinations, stale
targets, a localized Deleted Items folder, message and folder counts,
host confirmation, cancellation and timeouts. A failed or uncertain
write stops the batch and reports earlier outcomes. No live batch writes
were performed. A future authorized test could compare a selection of two
disposable messages in Outlook with individual moves and check both parents
in an independent session.

## 2026-12-15 · macOS distribution and login persistence

The 0.2.0 candidate keeps the Hx wire identity and sign-in flow unchanged.
CLI self-tests now require one address supplied by the selected session.
The synthetic suite, a temporary macOS Keychain round trip and a temporary
Homebrew Python 3.13 installation of the packaged wheels passed. No live
mailbox was opened. The next distribution check is a clean Mac upgrading
from one published tap version to a second, including the release notice
and a fresh Claude Desktop connection using the same profile.

### Encrypted cache and local tap

A local Apple Silicon Homebrew tap installed 0.2.0 with the already installed
Python 3.13. A disposable macOS Keychain and synthetic database verified
SQLCipher 4.20.0, reopen and trigram search. Agent setup in a temporary home
preserved unrelated servers and registered the stable Homebrew path. The
synthetic suite covered refusal of plaintext databases, unavailable keys,
encrypted provider data, attachment rows, WAL and metadata tampering.
No production sign-in or live mail operation was used. Windows and a
published update across versions remain untested.

## Account signatures · December 16, 2026

The CLI rendered a linked HTTPS logo, bold name, contact lines and links
inside the existing SaveDraft HTML. Fresh readback confirmed the rendered
markup. A separate CLI read confirmed one signature on the unaddressed
draft. The remote logo did not render in Outlook. A revision-checked edit
replaced it with an embedded PNG. The HTML references `cid:<id>`, and
CreateAttachmentDraft uses `0.35/0.38=1` and `0.35/0.39` for that ContentId.
A separate fresh fetch confirmed the matching inline flag and ContentId,
and downloading the PNG returned identical bytes. No email was sent.

New mail and reply defaults are encrypted local settings in
`exchange_mail/signatures.py`. No new Hx root is involved. Synthetic
peers cover placement above quoted history, editing, a changed signature,
link substitution and cancellation at the MCP confirmation prompt. Reply
rendering in Outlook and delivery to other mail clients need separate checks.

## Confirming a saved draft by revision · December 16, 2026

The saved-revision path uses the existing 13.31 fetch and 1.62 submission.
It binds the HTML, thread, sender, address lists, file metadata and content
IDs before review. The second fetch must match the entire first record.
The request references the existing file keys. No quote is reconstructed.

Synthetic MCP tests covered an edited reply with multiple recipients, Cc,
Bcc, linked quoted content, an inline logo and a regular file. They also
covered stale revisions, an attachment swap during confirmation, cancellation,
incomplete recipient and file metadata, and duplicate submission protection.
There was no live submission. In an authorized delivery test, check how
Sent Items represents Bcc, parent indices and attachment IDs. Unexpected
differences must remain unconfirmed and must never trigger a resend.

## Desktop beta approval and cache integration · December 17, 2026

The desktop bridge uses the existing encrypted cache and live provider. No
new protocol fields were inferred. The native approval path holds an exact
draft snapshot in memory, closes the provider, releases the serialized worker
and waits for a decision on a private local socket. After approval it reopens
the account, checks permissions, compares the complete record and uses the
existing guarded submission and Sent Items verification.

Synthetic tests exercised read-state preservation, an audience change,
permission revocation, replay protection, timeout, disconnect, blocked remote
images and one verified submission. An isolated packaged worker accepted the
native app and rejected a plain interpreter on the approval channel. No real
mail was fetched or sent for the desktop beta. A future authorized self-send
can compare Outlook's rendering of a saved signature against the WebKit preview.

## 2026-12-17 · Baton 1.1 provider separation

A live Yahoo app-password test authenticated directly over IMAP and opened
Inbox read-only. It saved no credential and fetched no messages. This test
establishes no claim about how Outlook itself connects to Yahoo. A synthetic
IMAP peer exercises folder discovery, paging, reads, attachments and literal
search. No Hx wire changes were made. The next live check is an opt-in,
read-only comparison of folder and message counts and unchanged read flags.

## 2026-12-17 · Baton Yahoo live checks

These are direct Yahoo IMAP and SMTP observations, independent of Hx.
A saved private profile worked across CLI processes. The Drafts folder
kept a saved item without the Draft flag and Yahoo added headers. Validate
the special-use folder, UID mapping, recipients, thread, body and files
before accepting a normalized readback. A draft edit produced a new UID.

Two approved self-addressed SMTP deliveries appeared in Inbox and Sent,
with no matching draft remaining. The second retained its reply parent
and its attachment matched byte for byte. Reads left both unread.
Reference lookup, cached thread grouping, date filtering and cross-folder
server search found the expected test messages. A bounded history scan
resumed at the previous checkpoint.

[Yahoo documents IDLE](https://senders.yahooinc.com/developer/documentation/)
for arrivals and updates. Both read-only and writable folder selections
accepted IDLE. These tests did not demonstrate prompt unsolicited delivery.
A quiet renewal found a new reply. The change counter path caught a test
star change on the second check. The star and unread status were restored.
Count these separately from push notifications. A manual worker connected
and stopped. The next live check should time independent external delivery
while the listener runs. Never infer a permanent deletion from a window exit.

## 2026-12-17 · Gmail through the shared IMAP engine

A private Gmail profile authenticated with an app password and advertised
`X-GM-EXT-1`. A bounded read-only CLI check confirmed native search, label
metadata, a server thread lookup and an offline body matching the live read.
A message selected through Inbox and All Mail retained its Gmail message
reference, thread ID and read state. No mailbox changes or MCP grants were
made. This is separate from the Hx observations.

Synthetic peers cover label changes, archive, moves to Trash and restoration,
draft replacement, SMTP submission and the managed MCP boundary. Next live
checks require a dedicated test message and approval for the specific writes.
Verify readback and any delivery independently. IDLE latency remains unmeasured
on Gmail.

## 2026-12-17 · Gmail delivery and label readback

A live Gmail CLI test saved and edited a formatted draft, verified its
replacement, and sent it and a threaded reply to the same mailbox after
separate Mac approvals. Independent reads found two messages in one Gmail
thread, matching IDs in Inbox and Sent, the expected reply parent and no
remaining test drafts. Both summaries appeared in the local cache before
live delivery lookups. The temporary worker was stopped after testing.

| Observed change | Worker trigger | Seconds to local observation |
| --- | --- | ---: |
| First delivery, push-only | IDLE notification | 24.9 |
| Reply, default settings | Counter change | 4.9 |
| Add label, push-only | Quiet renewal | About 57 |
| Remove label, default settings | Counter change | About 3 |

Delivery times start at SMTP acceptance. Label times start at completion of
the local write and readback. Each timing is a single observation. Push-only
missed a label event before renewal. Keep the counter checks available and
distinguish their trigger from an unsolicited IMAP notification. Next test
would compare delivery from an independent sender under the same conditions.

Created, assigned, removed and renamed one custom label. Gmail omitted the
selected label from the message's label list in that view. The client now
includes membership established by FETCH in the selected custom mailbox.
After a verified rename it updates exact paths across cached message views.
A second rename verified the result offline in Inbox, Sent, All Mail and
the custom mailbox before a live read. The read and star states matched.
Offline tests exercise nested labels as well.
