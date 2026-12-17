# Observing Outlook Hx with mitmproxy

Use this guide to answer a specific question about Outlook for Mac, such
as which operation renames a folder or which notification follows a move.
The [protocol map](PROTOCOL.md) lists implemented operations. [HX.md](HX.md)
is the experiment log. The CLI and MCP work without a proxy.

All examples run from the repository root. **`capture/` is source code.
`captures/` is private local data.** A fresh clone contains no recordings.
Use authorized test data and a signed-in test profile. Never ask for a
password, token, session file or raw capture in chat.

## First choose the least data you need

1. Search existing notes and source. For example, `rg -n 'GetFolder|4\.30' capture exchange_mail hx_live_provider`.
2. Check the available local reports by filename. Prefer an existing filtered
   report or a synthetic test over another live run. Old JSONL reports may
   contain private fields. Inspect the writer before displaying a report.
3. For an existing authorized flow file, run the offline summary below.
4. For a missing observation, agree on the test object, allowed action,
   expected effect and cleanup. Use an Outlook-only diagnostic. For a
   write, isolate one disposable object and capture a baseline before
   changing one variable. Keep login and unrelated activity out of the run.

## Offline inspection

Check the tools and local storage. The examples were exercised with
`mitmdump` 12.3.1 on macOS. The mitmproxy executable is separate from the
project's Python environment.

```sh
command -v mitmdump
mitmdump --version
umask 077
mkdir -p captures
git check-ignore captures/example.jsonl
find captures -maxdepth 1 -type f -print
```

Set `FLOW` to a local file you have permission to analyze. The example
filename is a placeholder. `-n` disables the proxy server, `-r` reads
saved flows and `-s` selects a local addon. These commands make no Exchange
requests. They do not import mail into the user's database.

```sh
FLOW="$PWD/captures/example.flows"
mitmdump -q -n -r "$FLOW" -s capture/hx_summary.py
RUN=$(mktemp -d "$PWD/captures/offline.XXXXXXXX")
HX_TIMELINE=1 mitmdump -q -n -r "$FLOW" -s capture/hx_summary.py > "$RUN/timeline.json"
HX_TREE_REPORT="$RUN/tree.jsonl" mitmdump -q -n -r "$FLOW" -s capture/hierarchy.py
```

The summary counts complete exchanges, failed or empty replies and likely
two-document layouts. The optional timeline adds times and application
roots. Its legacy parser can label valid traffic `unknown`. It does not
validate service success. The hierarchy report pairs events by `n` and
uses aliases that only compare within that run. A streamed response may
be absent from a saved flow. Use the live stream addon when timing or
fragmentation matters.

For a single private response frame or decoded application document use
`./mail --json --hx inspect-reply < captures/reply.bin`. The input must
already be one complete reply or document. A flow file, multiple frames
or an outbound request will not work. An `unclassified` reply can still
have a recognizable operation. A bare document cannot prove service status.

The separate `./mail --hx import` command stores decoded mail and normally
replaces the capture snapshot. It is unnecessary for these diagnostics.
See [offline decoding](../README.md#try-the-hx-decoder-and-draft-preview).

## Live Outlook diagnostic on macOS

Use only on a machine and mailbox authorized for this testing. The proxy
can see private traffic in memory even when an addon writes only counts.
Use a dedicated test profile when available.

### Preflight

- Have the user finish sign-in before the diagnostic. Save open work and
  fully quit Outlook when authorized so it opens a fresh connection.
- Use an approved mitmproxy installation providing `mitmdump`. Check
  `mitmdump --help` for local mode. The Mac must already trust the intended
  mitmproxy test CA and allow its local capture extension. If either is
  missing, stop for the owner's setup or use offline analysis. Do not
  disable certificate validation or change device policy.
- Review the selected addon's filters and output. Confirm the marker in
  source matches the planned test. Pick a new report filename for each
  run. Several addons refuse to overwrite an existing file.

### Example for folder actions

Run this in a foreground terminal. It targets Outlook by process name and
limits TLS inspection to the three Exchange hostnames recognized by the
folder addon. It sets no system HTTP proxy and requests no raw flow file.

```sh
umask 077
mkdir -p captures
RUN=$(mktemp -d "$PWD/captures/outlook.XXXXXXXX")
printf 'Private report directory: %s\n' "$RUN"
HX_TREE_REPORT="$RUN/tree.jsonl" mitmdump -q \
  --mode 'local:Microsoft Outlook' \
  --allow-hosts '^(outlook\.office365\.com|outlook\.office\.com|outlook\.cloud\.microsoft):443$' \
  -s capture/hierarchy.py
```

1. Check for startup errors. In a second terminal verify the new report
   contains a `started` event. This indicates addon readiness. A request
   row after Outlook opens establishes that traffic reached the addon.
2. Reopen Outlook. Let startup traffic settle. Record the time and perform
   the single approved action. Example experiment for a disposable folder
   is one rename to a synthetic marker. Do not reuse a pre-existing folder
   from an older test without authorization.
3. Wait for the matching reply and a server-side observation. Local UI
   changes can precede sync. For a stream, look for the later notification.
   For a delayed draft, wait for another client or a fresh read.
4. Press Ctrl-C in that terminal, let the process exit, then check for the
   `stopped` event. This addon also has a 15-minute timer. Stop the proxy
   before independent CLI verification. Restore the agreed test state and
   leave the user's app as you found it.
5. Compare the same-run aliases across request, response and notification.
   Verify the result through an independent fresh session using the public
   CLI. Keep only synthetic examples and aggregate findings in Git.

This summary prints event types and root counts without printing field
values. Run it in the original terminal after stopping the diagnostic.

```sh
.venv/bin/python - "$RUN/tree.jsonl" <<'PY'
from collections import Counter
import json, sys
with open(sys.argv[1]) as source:
    counts = Counter((row["event"], row.get("root", "-")) for row in map(json.loads, source))
for (event, root), count in sorted(counts.items()):
    print(event, root, count)
PY
```

### Choose an addon

For a different live addon replace **both** the report variable and the
`-s` path in the example. Keep the process and host filters. Read each
addon's marker list before use. Only the hierarchy example above uses the
specific event summary shown.

| Question | Addon and inputs | Important limits |
| --- | --- | --- |
| Folder tree, moves, subscriptions | [hierarchy.py](hierarchy.py) · `HX_TREE_REPORT` | 15 min. Counts, per-run aliases, whitelisted test names and streamed folder updates. |
| Folder create, rename, delete | [folder_actions.py](folder_actions.py) · `HX_FOLDER_REPORT` | 10 min. Fixed markers. Correlates a delete with a same-run test creation. Special mapping slots can store real folder keys. |
| Read state, flags, categories | [item_actions.py](item_actions.py) · `HX_ACTION_REPORT` and `HX_TEST_DIGEST` | 10 min. The digest is the hex part of the selected test message's `hx:` hash, distinct from its local number. Excludes fetch, draft, submit, search and streams. |
| Master category list | [category_shape.py](category_shape.py) · `HX_CATEGORY_REPORT` | 15 min. Use a fresh JSONL file. With permission create the unassigned markers `HX_CAT_RED_01` and `HX_CAT_BLUE_02` separately. Check the live list independently. Never delete or edit pre-existing categories for a diagnostic. |
| Search filters and paging | [search_shape.py](search_shape.py) · `HX_SEARCH_REPORT` | 10 min. Use a synthetic search such as `HX_FILTER_TEST`. Logs selected controls and page counts. |
| Push vs single response | [stream_shape.py](stream_shape.py) · `HX_STREAM_REPORT` | 5 min. BeginSync only. Includes selected transport metadata and frame structure. |
| Inbox reply status and thread expansion | [conversation_shape.py](conversation_shape.py) · `HX_CONVERSATION_REPORT` | 7 min. Set `MARKER` to a unique synthetic subject marker before starting. Records selected header flags, temporary aliases, operation shapes and Exchange connection counts. Excludes login, submission, saving drafts and attachment transfers from document reporting. |
| Reply threading | [reply_shape.py](reply_shape.py) · `HX_REPLY_REPORT` | 7 min. Matches a test subject or `HX_REPLY_CHECK` in a save request. |
| Draft lifecycle | [draft_check.py](draft_check.py) · `DRAFT_CHECK_LOG` | 20 min. Fixed markers, segmented aliases. Summarize one segment with `.venv/bin/python capture/hx_trace.py REPORT.jsonl`. |
| Historical manual mapping | [folder_index.py](folder_index.py) · `HX_FOLDER_REPORT` | May retain raw folder identifiers. Ordinary folder discovery now uses GetFolder. [import_folders.py](import_folders.py) replaces a private map. |

### Calendar discovery

[calendar_shape.py](calendar_shape.py) watches both Exchange Hx service
channel paths. It keeps tag counts, scalar types, command numbers, elapsed
clock readings, coarse route categories and interval statistics. It emits
no raw dates, paths, headers, correlation keys, addresses or event text.
Keep even this report private. To inspect existing authorized flows offline
with the variables from the offline example, run

```sh
HX_CALENDAR_REPORT="$RUN/calendar.jsonl" mitmdump -q -n -r "$FLOW" -s capture/calendar_shape.py
```

For a live run use the Outlook-only example with `HX_CALENDAR_REPORT`
and `-s capture/calendar_shape.py`. Use a new file. After authorized
startup wait for a baseline request and reply. Record elapsed time, change
the visible week, verify its date header, return to Today and restore
the prior view. Leave events, invitations and selected calendars untouched.
Stop with Ctrl-C. The timer is five minutes and the report stops collecting
after 2,000 rows. A final `stopped` row records route totals.

Join rows on `n`. A `reply` requires matching envelope fields and status
zero. For the candidate 20338 exchange check `range.target_matches`,
`whole_days` and the interval counts. The target comparison checks only
the request against the reply. It says nothing about mailbox ownership.
The addon decodes identity and gzip within the 8 MiB stream buffer limit.
Other encodings, excluded roots and other hosts limit negative findings.
An idle report alone cannot prove where Outlook obtained its events.

## Investigating an operation with no existing filter

Use the existing addons as examples. A missing event can mean the filter
excluded it. Look for hardcoded roots, body size caps and marker checks
before concluding the operation is absent.

- Start with a short baseline and action comparison. For one selected
  test action, collect directions, times relative to the action, operation
  roots, command number, allowlisted family, tag paths, scalar types,
  multiplicities and status. Add per-run keyed aliases only when comparing
  identities. Preserve the order of repeated elements.
- Filter on exact Exchange hosts and the service-channel path. Exclude
  authentication traffic. Avoid logging full URLs, headers, envelopes,
  exception text, opaque bytes, subjects, bodies or addresses. Use bounded
  parsing and a short shutdown timer. Keep streamed chunks flowing unchanged.
- Use [osa_schema.py](osa_schema.py) as an optional independent naming clue
  when authorized Outlook Osa logs already exist. Run
  `.venv/bin/python capture/osa_schema.py` or use `--choose` for the native
  picker. The helper accepts the Main Profile Osa directory and creates
  `captures/osa-schema.json` once. It emits ordered XML tag shapes and
  counts. If access is denied, respect the OS permission and continue with
  synthetic fixtures. A field name alone does not establish wire semantics.
- Repeat with one changed input and compare with the baseline. A background
  fetch may simply reflect a write. Use the [evidence template](PROTOCOL.md#experiment-record)
  before implementing a new operation. Generate fresh requests through the
  existing provider. Never replay a captured session.

## Troubleshooting

| Symptom | Next check |
| --- | --- |
| Only start and stop rows | Verify Outlook was reopened after startup, the process filter matches, the approved test CA is in use, and the marker and root filters match. Avoid broadening to unrelated apps or login hosts. |
| Empty reply or no final response | Check for an open stream, content encoding, a size cap or early shutdown. A missing response does not justify resending a write. |
| HTTP 200 but unexpected state | Check service status, correlation, application root, per-record results and independent readback. |
| No live Hx traffic for a UI action | Check a second client for sync. The action may be local, delayed or served by another API. Record it as unresolved. |
| Existing log file or addon reload | Start a new private run directory. Never combine aliases across runs. |
| CLI works but MCP appears unchanged | Check the installed build and reconnect a fresh host session. See [release workflow](../README.md#keeping-the-installed-server-up-to-date). |
