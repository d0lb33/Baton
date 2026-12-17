# Hx live provider review · December 14, 2026

**Historical review.** The original recommendation was to hold unattended
use and live writes. This document records the findings and handoff at that
time. Later work changed session handling, folder discovery, writes and
coverage. Use the [current operation map](PROTOCOL.md) and [dated checks](HX.md)
to assess current behavior. A successful exchange alone cannot demonstrate
enforcement of mailbox policy.

I reviewed the local provider package, the changes to the HTTP transport and
protocol notes, and the integration with the session, channel, cache and tools.
The line numbers below refer to the original review snapshot after the write
retry guard. They predate the changes listed in the resolution table. The provider source is in
[`hx_live_provider/hx_live/__init__.py`](../hx_live_provider/hx_live/__init__.py).

## Resolution and handoff

| Finding | Behavior at review time |
| --- | --- |
| Policy and identity | Hx accepts saved or supplied client IDs with valid UUID syntax. A policy challenge returns `hx_policy_required` without automatic acknowledgement or provisioning retry. Policy enforcement itself remains external work. |
| Initial responses | Startup and enumeration validate the echoed request fields, service status and application operation before consuming data. |
| Parser | One bounded decoder handles the native summary collection. A malformed page aborts the initial batch before any cache updates. |
| Account switching | Each live operation checks the original account, app, tenant, scopes and sign-in generation. File locking plus compare-and-replace prevents stale refreshes from replacing a newer login. |
| Mutation retries | The live provider makes one HTTP attempt per mutation. Ambiguous outcomes still require readback. |
| Result coverage | The CLI and tools flag partial windows. Offsets beyond the 25-item live window report `hx_page_unavailable`. Server paging is still missing. |
| Capabilities | Tools omit unsupported operations and the CLI rejects them before initial sync. `--hx-cache` reads only the selected account's prior SQLite data. |
| Errors | Empty error responses retain the service error category. Only known safe categories pass through provider redaction. |
| Delivery | The obsolete transport is gone. The uv workspace installs the provider and host together. Generated package metadata is ignored. |

### Remaining work for an authorized environment

1. **Mailbox administrator** — Confirm that the client application and
   direct mailbox access are permitted. Identify the applicable device
   policy and a supported way to enforce it. Do not assert compliance
   without implementing the requirements. An accepted login alone is
   insufficient evidence.
2. **Local agent** — With an approved test account, verify fresh sign-in,
   status, Inbox, and a full read after these changes. Check that an
   unsupported policy ends the session without an acknowledgement. Keep
   credentials and raw mail out of test output.
3. **Provider work** — Implement server-side pagination and folder
   discovery using supported interfaces. Verify more than 25 messages,
   an empty folder, multiple folders, and a draft reopened in a new process.
   Confirm each provider capability before advertising it. The remaining
   unsupported operations are mark read/unread and attachment add/remove.
4. **Write validation** — Use disposable test data. Verify draft, edit,
   move and attachment changes by independent readback. Confirm that a
   timeout does not cause a second submission. Keep sending disabled
   outside the explicitly authorized self-test.

### Post-review verification

The offline suite covers the original malformed replies, uncorrelated
responses, empty error frames, policy refusal, account changes, stale
refreshes, unsupported tools, partial coverage, multiple supplied pages,
cross-session drafts and cached-only reads. A clean isolated install uses
`uv sync --locked --all-packages --no-editable`. The test suite uses
synthetic accounts, replies and HTTP mocks. No live mailbox behavior was
retested.

## High priority findings at review time

1. **The provider acknowledges policy without evaluating it.** Provider
   lines 303–320 read identifiers from the settings reply. They do not check
   whether the client implements or enforces the returned requirements.
   The client also identifies itself as Outlook. A successful response and
   an accepted sign-in do not establish that another application is approved
   or compliant. Do not deploy this as a compliant client. Require an
   authorized client identity and evidence of policy enforcement. Unsupported
   policy requirements should stop the session.
2. **Initial responses bypass the channel's correlation checks.** Provider
   lines 295–301 and 322–333 check a service status, then pass transformed
   bytes to the cache. The normal channel's request and operation matching
   never runs for these bytes. A mock reply for a different request number
   returned success from `_exchange`. Reject unrelated or unexpected replies
   before deriving session state or populating SQLite. Test that no rows
   change if any response in a batch fails validation.
3. **Malformed data can look like valid mail.** Provider lines 126–133 and
   200–245 implement a second binary parser. Record matching depends on
   depth and the final tag. The parser does not verify the ancestor path,
   final stack, or all length bounds. A synthetic record under the wrong
   root and one with a missing closing tag both produced an Inbox row.
   Truncating within the record produced a valid-looking empty listing.
   Require a complete, correctly rooted input and distinguish a verified
   empty result from a failed decode. Reuse the bounded parser where possible.
4. **A session can outlive the account selected in the CLI.** Provider lines
   251–259, 266–269 and 365–369 retain a settings object across calls.
   If another process switches accounts, the first session can keep acting
   as the previous account. A later cache refresh can overwrite the new
   login through [auth.py](../exchange_mail/auth.py) lines 86–88. Bind
   sessions to the active account and app registration, and protect updates
   to shared login state from stale writers. Test two overlapping sessions
   with synthetic accounts.
5. **Automatic retries included writes. Fixed in this review for the
   live provider.** A provider retry bypassed the channel's one-shot
   safeguard. The same correlation number does not guarantee server-side
   deduplication. Provider lines 266–293 and 342–359 now prevent a second
   HTTP attempt for a mailbox change. [Regression tests](../tests/test_live_write_guard.py)
   simulate HTTP and service rejections for draft, move and self-send.
   The guard provides at most one attempt per invocation. It cannot prove
   the server's final state after a lost response.

## Functional gaps

- **Only the first page is available.** Provider lines 188–197 and 322–333
  request a fixed 25-item window. CLI offsets operate on those rows locally.
  A request for page two can look empty even when more mail exists. The
  local cache currently contains only Inbox rows for the Hx account.
  [HxClient](../exchange_mail/hx_client.py) lines 208–212 and 451–455
  require current message and folder references. A draft created in one
  invocation may be inaccessible in the next, and a move can lack a
  destination. Report partial coverage explicitly. Test multiple pages,
  an empty folder, and a draft reopened in a new session.
- **Three advertised operations have no provider route.** Provider lines
  37–38 and 335–347 omit read-state changes, attachment upload and
  attachment removal. [HxTools](../exchange_mail/hx_tools.py) lines 106–116
  enable changes according to caller flags alone. Hide unsupported operations
  and return an explicit capability error before attempting a write.
- **Some failures lose their meaning.** Provider lines 295–301 and 352–358
  require an application document before checking the response status.
  An error with no application body can become a parse error.
  [hx_session.py](../exchange_mail/hx_session.py) lines 64–86 also flatten
  provider errors into a generic session failure. Preserve safe error
  categories while excluding server text, credentials and mailbox content.

## Maintenance and delivery

- [auth.py](../exchange_mail/auth.py) lines 139 onward define a separate
  transport with a fixed command and its own retry loop. The installed
  provider uses its own HTTP code. The provider guard does not cover
  callers of that older transport. Retire unused code or clearly scope it
  to read-only diagnostics before reuse.
- The new [package](../hx_live_provider/pyproject.toml) imports the host
  project. It was discoverable from the project environment, but the host
  import was unavailable from the provider directory alone. The provider
  and test file were untracked at review time. Exclude generated
  `*.egg-info/` from version control. Test a clean checkout before release.
- The README and earlier notes predate the local provider. Distinguish the
  other agent's reported live trial from offline checks. Record the fixed
  page size, incomplete operation support and policy limitations.

## Original review evidence

The project environment exposed the `live` entry point. A read-only SQLite
check confirmed cached Inbox rows and a downloaded body.
No message text or saved credentials were printed. Cache state corroborates
the reported read. It cannot prove when the data was obtained or establish
that the connection is currently live.

The original 98 tests passed but did not exercise the live provider. The two
new offline tests also passed, bringing the total to 100. The malformed-input
and correlation checks above were separate local reproductions, not passing
regression tests. No live Exchange requests, writes, or sends were made in
this review.
