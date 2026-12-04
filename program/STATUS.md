# mailgate program status

mailgate is an MCP server that gives AI agents access to Apple Mail on macOS, within limits set by the owner of the
mailbox. MCP is the protocol that agent clients such as Claude Code, Codex and the Claude desktop app use to call
tools. The owner decides which actions are allowed (read, draft, send, organise, trash) and which accounts and
mailboxes the agent can see. The plan, its progress, the decisions and the open questions are all kept in this file,
so any session resumes from here; the private facts this file leaves out are in `program/LOCAL.md`.

## Where things stand (4 Dec 2026)

mailgate is public: the repository is open, v0.1.0 was released on Pablo's go of 3 December, v0.1.1 followed the same day with the fixes from the audit, v0.1.2 on 4 December added the Claude desktop app extension, and v0.1.3 the same day carried the fixes of the audit after it. Phases 0 to 5, 7 (up to the release) and 10 are done and checked on the real Mail of the development Mac, with changes made only on the two test accounts. Every send option passed live on both test accounts with Pablo clicking, and the Claude desktop app read and sent through mailgate. Full Disk Access is a setup step (`mailgate access`), and Mail scripting is the fallback for a program without it.

The Claude desktop app extension (step 4.4) was first released with v0.1.2 and is attached to every release since, now as `mailgate-0.1.4.mcpb`. Since v0.1.4 it also shows mailgate's settings inside the conversation when the owner asks Claude for them. It installs in the app with a click and executes itself again with responsibility disclaimed, so that macOS checks its own Python; if that restart fails, the server stays closed and offers only `mail_policy`. On the development Mac, where the app uses Homebrew's `uv`, the app updated the installed extension from 0.1.1 to 0.1.2 and then to 0.1.3, and after a full quit and restart mailgate answered `mail_policy` on the index path with the app's Python, with no waiting parent process and nothing left running from before the quit. On a Mac without a `uv` of its own, the app downloads `uv` 0.9.7 (pinned by checksum in the app). A run from the shell on 4 Dec reproduced that path with the same archive, the app's environment and a PATH holding only the system folders. In that run, `uv sync` downloaded Python 3.12.12 and installed v0.1.3 from the lock file. The launch through the app's disclaimer helper then gave the same three processes as in the app (helper, `uv`, server), with the server responsible for itself, and the server listed the read-only profile's tools and exited cleanly. The run stopped before any call that reaches Mail, so the first Mail call on such a Mac is still untried. That call will ask for Mail control for the app's Python unless Full Disk Access was given first with `mailgate access`. The extension's work was audited in `program/AUDIT-2026-12-03c.md`.

Full audits followed each release: `program/AUDIT-2026-12-03b.md` after v0.1.0, `program/AUDIT-2026-12-03c.md` on the desktop extension before v0.1.2, and `program/AUDIT-2026-12-04.md` after it. The install for the first user (step 7.4) waits for Pablo, who chose to do it later. Phases 8 (signed helper) and 9 (ChatGPT) are later work.

## Decisions

| Topic | Decision | Source |
|---|---|---|
| Users | A tool for everyone: a settings screen for people who do not edit files, a policy file and a command line for technical users, and both install routes (installed by someone else, self-install). | Pablo, 2 Dec |
| Clients | First version: Claude Code, Codex and the Claude desktop app. ChatGPT is a later phase, after a test of OpenAI's tunnel on a real account. | Pablo, 2 Dec |
| Threat model | Agent mistakes and agents misled by mail content (prompt injection). | Pablo, 2 Dec |
| Enforcement | Plugin-style first: the client starts the gateway, written in Python. A signed helper app that holds the macOS consent for Mail is a later phase, after a small test proves how macOS attributes that consent. | Pablo, 2 Dec |
| Audience | Public open source under the MIT licence. The repository stays private until Pablo approves the release. | Pablo, 2 Dec |
| Write tests | Only on one designated test account, inside its mailbox `mailgate-test`; test sends go only to that account's own address. The account is named in `program/LOCAL.md`. | Pablo, 2 Dec |
| Desktop route | Pablo installs the Claude desktop app on the development Mac when that phase starts. | Pablo, 2 Dec |
| Name | `mailgate` is the working name for repository, package, command and server; it can change before release. | default |
| Stack | Python 3.12 or later, uv, hatchling, `mcp>=2.3,<3` with `MCPServer` over stdio, pytest, ruff: the stack of the author's other MCP tools. | default |
| Policy format | JSON at `~/.config/mailgate/policy.json`, mode 600, written atomically under a lock, re-read when it changes. | default |
| Tool exposure | Tools whose capability the active profile does not grant anywhere are not registered at all. Annotations such as `readOnlyHint` are set accurately but never relied on. | default |
| Message selection | Every tool takes message handles returned by search or thread tools; no tool selects a message by subject text. | default |
| Send default | `draft_only`: no send tool exists unless the policy turns sending on. Phase 10 renames it Off. | default |
| Read path | With Full Disk Access: listing, search and threads from Mail's index database (read-only), bodies from message files. Without it: Mail scripting, bounded to recent pages on large mailboxes (see "Access to Mail"). Changes always go through scripts. Measured: 0.05 s against 42 s for the newest 50 of an 86,525-message inbox. | default, 2 Dec; Pablo, 3 Dec |
| Script language | JavaScript for Automation, values through `argv`, JSON output; AppleScript only where JXA has a defect for an operation. | default, 2 Dec |
| IMAP write tests | A second test target: a folder `mailgate-test` in an IMAP account of Pablo's (named in `program/LOCAL.md`); sends only to that account's own address; its other folders stay read-only for tests. | Pablo, 2 Dec |
| First user's client | The Claude desktop app, so the desktop extension and a settings screen opened by double-click are on the critical path. | Pablo, 2 Dec |
| Composing | Drafts and sends go through Mail's scripting with a visible compose window (about a second on screen); no account passwords are handled by mailgate. | Pablo, 2 Dec |
| Release | Held until phase 10 was done, then released: repository public and v0.1.0 tagged on 3 Dec. The install for the first user comes later, from the public release. | Pablo, 3 Dec |
| Desktop route | The Claude desktop app is served by `mailgate install claude-desktop` (run by `install.sh` when the app is present), which writes the app's own server configuration, or by the desktop extension (`.mcpb`, type `uv`, built by `tools/build_mcpb.py`). The extension starts mailgate again with responsibility disclaimed, so Full Disk Access and Mail control go to the extension's own Python instead of `uv`. | default, 2 Dec; Pablo, 3 Dec |
| Release v0.1.2 | The desktop extension is released as v0.1.2, with the `.mcpb` built from the tagged commit attached to the GitHub release, after an independent review of the new code. | Pablo, 3 Dec |
| Failed restart | If the desktop extension's disclaimed restart fails, the server stays closed: it offers only `mail_policy`, which states the problem, and never talks to Mail under `uv`'s responsibility. The alternative, carrying on under `uv`, would make macOS ask whether `uv` may control Mail. | Pablo, 3 Dec |
| Release v0.1.3 | The fixes of the audit after v0.1.2 are released as v0.1.3 the same day, so main does not carry code the latest tag lacks under its version number. | Pablo, 4 Dec |
| In-app settings | The desktop extension shows mailgate's settings inside the conversation, with full editing; a widening save waits for the native dialog, as on the browser page. Released as v0.1.4 before the first user's install. | Pablo, 4 Dec |
| Codex registration | mailgate registered in Pablo's Codex with the read-only profile (a backup of the config is kept in `~/.local/state/mailgate/backups`); a `codex exec` run saw the seven read tools and no send tool. | Pablo, 2 Dec |
| Handles | A handle carries the index row id and the message's RFC Message-ID, so it can be found again if a move gives the message a new row. | default, 2 Dec |
| Access to Mail | Full Disk Access is a setup step again: the installer runs `mailgate access` (names the program macOS checks and opens the pane) and `mailgate doctor` reports a missing grant, for the terminal and for any agent app whose server read through scripts. Mail scripting is only the fallback, usable on small accounts; it took 2-3 minutes per page on the 86,525-message inbox. This replaces the 3 Dec morning choice of scripting first. | Pablo, 3 Dec (after the large-inbox measurement) |
| Send options | Four ways of sending, one per profile: Off (the agent writes drafts, the person sends from Mail), Open in Mail (the agent's send opens the draft in a Mail compose window and the person presses Send), Ask each time (mailgate's dialog) and Send without asking (sends in the background, hourly cap kept). A list of trusted recipients can get its own option, apart from everyone else; it replaces the `allowlist` mode, which older policies keep working under. | Pablo, 3 Dec |
| Settings page | Redesigned before the release after Pablo found the content right and the look poor; he approved the new design. | Pablo, 3 Dec |
| Gmail labels | A Gmail message belongs to its INBOX and user labels; only without those to Gmail's own labels (siblings of All Mail: Important, Starred, Sent, Spam, Trash, Drafts); only without any label to All Mail. Without this, "only INBOX" hid 4,894 of 89,107 Gmail inbox messages (those also marked Important). | default, 2 Dec |

## Steps

States are `todo`, `doing`, `done`, `moved` and `blocked`.

### Phase 0: foundation and spikes

| # | Step | State | Evidence |
|---|---|---|---|
| 0.1 | Repository skeleton: licence, `pyproject.toml`, `CLAUDE.md`, this file, `tools/check_tree.py`; private GitHub repository | done | commit 6dbea87; tree check reads 6 account identities from Mail and rejects a probe file holding a real address |
| 0.2 | Read-speed measurements on a 86,525-message inbox and a 4,183-message one, one query at a time on an idle Mail; decide whether script reads are enough or search needs Mail's index | done | Scripts: 42 s for the newest 50 on the large inbox. Index: 0.05-0.3 s for every listing and search tried. Decision: reads from the index ("Read path" below) |
| 0.3 | Compare AppleScript and JavaScript for Automation on argument passing, structured output and bulk reads; check in the test mailbox whether a message id survives a move | done | JXA chosen ("Scripts" below). On Gmail the id survives a move, but the scripted move kept the INBOX label ("Moves on Gmail" below). Non-Gmail IMAP not tested: no writable account |
| 0.4 | Check that a confirmation dialog raised by a server started from Claude Code appears in front and returns the answer | done | 3 Dec: started by the Claude desktop app, mailgate's send dialog came up in front, Pablo clicked Send and the message went out (audit log and journal record it). Getting there needed two fixes (Gmail mailbox names, `mail_policy` without the index) and showed which program macOS checks ("Which program macOS checks" below) |
| 0.5 | Write the design spec in `docs/design.md` from the plan and the spike results | done | `docs/design.md`: parts, policy format, visibility rule (every mailbox of a message must be visible; Gmail labels count, All Mail only for archived mail), handles, read path, tools, sending, audit |

### Phase 1: policy core and read tier

| # | Step | State | Evidence |
|---|---|---|---|
| 1.1 | Policy schema, loader and evaluator, fail closed; decisions stored as fixture vectors in `tests/vectors/` | done | `src/mailgate/policy.py` (ee950b0); `tests/vectors/policy_decisions.json` and `send_options.json`, run by `tests/test_policy.py` |
| 1.2 | Gate and message handles | done | `src/mailgate/gate.py`: visible accounts (pinned identifiers), mailboxes, scoped search with paging, handles `m1-<row>-<gid>` re-checked on every use and followed by gid when the row changes, threads; a hidden and a missing message get the same refusal. Weakening the every-mailbox rule makes 4 tests fail |
| 1.3 | Backend interface and the in-memory fake | done | `src/mailgate/backend.py`, `tests/fake_mail.py`; 90 tests pass |
| 1.4 | Script backend: accounts and mailboxes | done | `src/mailgate/applemail.py`, `index.py`, `scripts.py`, `scripts/accounts.js`: accounts by script, mailboxes from the index, Gmail detected by its All Mail row |
| 1.5 | Search and listing inside the scope, with paging | done | Scope SQL enforces the every-mailbox rule on Gmail labels; live: newest 50 across two accounts 0.007 s, text search 1.35 s |
| 1.6 | Message read and the sanitiser | done | Bodies from `.emlx` (live: 0.005 s), script fallback `scripts/message.js`; `sanitize.py` with 15 HTML cases |
| 1.7 | Threads and attachment listing | done | Threads by conversation id (live 0.45 s); attachments from the message file |
| 1.8 | MCP server: registration by policy, `mail_policy`, audit log | done | `src/mailgate/server.py`, command `mailgate-mcp --profile --policy`; 13 server tests: only granted tools registered, unusable policy or unknown profile leaves only `mail_policy`, narrowing applies without restart, refusals reach the agent and the audit log, the log holds no subject, address or body |
| 1.9 | Live read checks with a policy that exposes two accounts; every other account must be invisible through every tool | done | `tests/test_live_read.py` (marker `live`), 7 pass. The first run found two defects, both fixed with unit tests: "only INBOX" exposed `INBOX/Trash` on a server that keeps folders under INBOX (INBOX now covers only itself), and a handle to a hidden row was followed by gid to a visible copy of the same message in another account (now only a missing row is followed) |
| 1.10 | Register in Claude Code as `mailgate` beside the old plugin; a fresh session sees only the allowed tools | done | Registered with `claude mcp add --scope local` for the mailgate folder only, read-only policy in `~/.config/mailgate/policy.json` (two accounts). A `claude -p` session listed exactly the seven read tools, reported the policy correctly, and got the refusal when it searched an account outside the policy |

### Phase 2: flags, organising, drafts, attachments (test account only)

| # | Step | State | Evidence |
|---|---|---|---|
| 2.1 | Journal, then `mail_mark` and `mail_move` with undo | done | `journal.py` (state synced before each change, outcome after), `actions.py`; live: flag and unflag 0.1-0.2 s each. A move on Gmail adds the label and keeps the old one, and the answer says so. `mailgate undo` exists (phase 4) but has no test and was not run live |
| 2.2 | `mail_create_mailbox` | done | Nested creation checked live; the mailbox list now comes from Mail (`scripts/mailboxes.js`) because the index lists only mailboxes that hold a message |
| 2.3 | `mail_draft`, `mail_draft_reply`, `mail_draft_forward`, `mail_drafts`, plain text | done | Live: draft 1.5 s, reply draft 0.8 s, both found again by handle and read back. Reply and forward drafts are built by mailgate (Mail's reply and forward save nothing without a window) |
| 2.4 | `mail_save_attachment` into the policy's folder only | done | From the message file, or through Mail for undownloaded attachments; hostile names stay in the folder, no overwrite. Checked live on 3 Dec on both read paths: a message with a text attachment, sent by Pablo from the Gmail test account to itself and filed in `mailgate-test`, saved with the same bytes, and a second save got a new name instead of overwriting. The check found that attachments Mail nests inside `multipart/alternative` were invisible on the index path; fixed in `sanitize.py` |
| 2.5 | Live write checks in `mailgate-test` of the test account | done | `tests/test_live_write.py`, 6 pass on the Gmail test account and 6 on the Aruba folder (`MAILGATE_TEST_DRAFTS=Drafts`): on Aruba a move really moves (0.4 s there, 0.1 s back) and drafts save (1.4 s); no compose message stays open |

### Phase 3: send and trash

| # | Step | State | Evidence |
|---|---|---|---|
| 3.1 | Confirmation dialog and the three send modes | done | Live with Pablo clicking (2 Dec): the dialog came up in front of Mail and returned his answer; Cancel left the draft unsent in Drafts. This also closes step 0.4 |
| 3.2 | Recipient patterns and the hourly cap | done | Allow-list asks for any recipient outside it; cap counted from the journal; unit tests |
| 3.3 | `mail_send` and `mail_trash`, with forced interaction in Claude Code | done | Send rebuilds the message from the draft, then trashes the draft and reports the sent copy's From; trash asks once per call; both tools carry `anthropic/requiresUserInteraction`; 205 tests pass |
| 3.4 | Live checks: sends only to the test address; a message carrying instructions must not lead to a send without the dialog | done | `tests/test_live_send.py` (marker `live_send`), 3 pass: Cancel refused, Send sent in 20 s including the click and from the test account's own address, Move to Trash moved the cancelled draft. Repeated on the Aruba account the same evening: sent in 13.7 s including the click, from the account's own address, nothing left open in Mail. The instruction-carrying message was not run as an agent test: in `confirm` mode no path reaches `send_message` without the dialog, which the unit tests check |

### Phase 4: setup for people and the three clients

| # | Step | State | Evidence |
|---|---|---|---|
| 4.1 | `mailgate setup` and `mailgate policy show` | done | `cli.py`: setup asks per account for a preset (or takes `--account NAME=PRESET --yes`), pins Mail's account identifier, writes the policy atomically with mode 600 after validating it; `policy show` prints a table, `policy check` validates |
| 4.2 | `mailgate doctor` | done | Run on the development Mac: policy, Mail scripting, Full Disk Access, which apps may control Mail (terminals flagged), the old apple-mail plugin in Claude Code and Codex, and registration in each client |
| 4.3 | `mailgate install claude-code` (plugin and marketplace manifest) and `mailgate install codex` | done | Installers for Claude Code, Codex and the Claude desktop app; plugin and marketplace manifests. Codex: registered with the read-only profile on the development Mac; a `codex exec` run listed the seven read tools, reported the policy correctly and found no tool able to send |
| 4.4 | `.mcpb` extension for the Claude desktop app, verified on the development Mac | done 3 Dec | Built with `tools/build_mcpb.py` (manifest 0.4, type `uv`, `mcpb validate` passes) and installed in the desktop app. The app downloads Python 3.12.12 under its `uv-runtime` folder and starts `uv run`, so macOS first held `uv` responsible and the extension read through scripts even with its Python granted. With a disclaimed restart (`src/mailgate/disclaim.py`, then as a child process) the same install read the index, showed the Gmail test account and reported no problems; the Mail control consent went to the extension's Python. `mailgate access` names that Python and doctor reports the extension. After the evening audit the server executes itself again in place (no second process); from the shell, along the app's chain, it is responsible for itself, reads the index with the app's Python, answers an MCP client across the exec, and ends on input closed and on a group SIGTERM. Released with v0.1.2 (step 7.5), where the same checks passed in the app |
| 4.5 | One-command installer for a Mac with nothing installed | done | `install.sh` (uv if missing, `uv tool install`, setup, install for the clients found, doctor, privacy-setting instructions). Checked: `uv tool install` into a temporary folder gives working `mailgate` and `mailgate-mcp`, and the wheel holds all 11 Mail scripts. The `curl … | bash` route works only once the repository is public |

### Phase 5: settings screen

| # | Step | State | Evidence |
|---|---|---|---|
| 5.1 | Local page opened by `mailgate settings`: accounts and mailboxes, preset per account and profile, send mode and recipients, recent activity | done | `settings.py`, `settings.html`; 127.0.0.1 at a random port, a key per launch, Host and Origin checked; tests over HTTP |
| 5.2 | A change that widens access asks for confirmation in a native dialog before it is saved | done | `policy.widenings` (10 tests); a widening save shows the list in a dialog and writes only after Save; narrowing saves at once |
| 5.3 | Check the screen in the browser, screenshots in the docs | done | Rendered with headless Chrome against a copy of the real policy: the six accounts, presets, mailbox counts, send mode, folder and activity show correctly. The Chrome extension could not open a 127.0.0.1 address (error page), so clicking through the page and the save dialog in a real browser is still to do, with Pablo. `install.sh` now creates a double-click launcher `~/Applications/mailgate Settings.command`. 3 Dec: Pablo checked the page; content right, look poor (step 10.5). 3 Dec, after the release: a screenshot made from example accounts is in the README (`docs/images/settings.png`) |

### Phase 6: fast reads (only if step 0.2 shows script reads are too slow)

| # | Step | State | Evidence |
|---|---|---|---|
| 6.1 | Search and listing from Mail's index database, read-only, same scope checks, script fallback | moved | Done in phase 1 (the index is the main read path); the scripting fallback came with step 10.3 |

### Phase 7: documentation, audit, release

| # | Step | State | Evidence |
|---|---|---|---|
| 7.1 | README with separate getting-started paths, the guarantee table and the threat model | done | `README.md`: what mailgate protects against per agent app, setup without and with a terminal, the policy, tools, how it works, known limits, development and live-test markers |
| 7.2 | Independent security review of the gate and the scripts, plus a review by Codex; findings fixed | done | `program/AUDIT-2026-12-02.md`: 3 high, 14 medium and 6 low findings fixed (or set aside with the reason), 301 tests pass, live checks pass again |
| 7.3 | Public release v0.1.0 | done | v0.1.0 tagged and released, repository public, on Pablo's go (3 Dec); full git history scanned first for this Mac's Mail identities, other addresses and home paths |
| 7.5 | Release v0.1.2 with the desktop extension attached, after an independent review; check the app's update path on the development Mac | done 4 Dec | Review in `program/AUDIT-2026-12-03c.md`. Tag v0.1.2 at 2af833e; the release carries `mailgate-0.1.2.mcpb` built from that commit, byte-identical to the build installed in the app. The app offered the update over 0.1.1; after Cmd+Q and reopening, `mail_policy` answered with read path index (audit log 08:34 UTC, read-path note names the app's Python 3.12.12); each server runs as helper, `uv`, server, with the server responsible for itself; no process of the earlier servers survived the quit. `uvx --from git+…@v0.1.2` installs version 0.1.2. |
| 7.6 | Release v0.1.3 with the fixes of the audit after v0.1.2 | done 4 Dec | Pablo's go of 4 Dec. Tag v0.1.3 at 2f88ff3; `mailgate-0.1.3.mcpb` built from that commit is byte-identical to the build installed in the app and to a rebuild from the tag. The app updated 0.1.2 to 0.1.3 on the second opening of the file (the first, before a restart of the app, installed nothing); the installed source files match the commit, `mail_policy` answered on the index path with the app's Python, and each server runs as helper, `uv`, server, responsible for itself. `uvx --from git+…@v0.1.3` installs version 0.1.3. |
| 7.7 | Settings panel inside the Claude desktop app (`mail_settings`, MCP Apps), released as v0.1.4 | done 4 Dec | Pablo's go of 4 Dec. `panel.py`, the settings page's second transport, 13 tests in `tests/test_panel.py`. Checked in the app on the development Mac: the panel shows in the chat and loads the accounts; the agent's own list of mailgate tools leaves out the four panel-only tools; Pablo saved twice from the panel, a narrowing written without a dialog and a widening written after he confirmed the dialog (open for less than 45 seconds), and the policy was then put back from a copy taken before the test, with the changed file kept in mailgate's backups. No key reached the panel through the tool result's `_meta`, so the key travels in the page. Not checked in the app: a widening save with the dialog open for more than a minute (unit tests only; Pablo skipped it), and whether the app shows the results of the panel's own calls to the model. |
| 7.4 | Install for the first users and move the author's own sessions from the old plugin | blocked | Pablo's go |

### Phase 10: send options, access without Full Disk Access, settings design (before the release)

| # | Step | State | Evidence |
|---|---|---|---|
| 10.1 | Design in `docs/design.md` before code: the four send options and trusted recipients (policy format, how older `draft_only` and `allowlist` policies keep working, widening rules, hourly and recipient caps, what happens to `anthropic/requiresUserInteraction` when no dialog is meant); the scripting read path (how each guarantee now resting on the index holds or fails closed without it: Gmail's every-label rule, the draft-copy rule, scoped counts, handles; which queries stay bounded on a large mailbox) | done | `docs/design.md` sections Reading Mail and Sending (commits 2fb783d, 0df99fa) |
| 10.2 | Send options and trusted recipients, with fixture vectors | done | policy, actions, settings and CLI; `tests/vectors/send_options.json` (11 cases); live send 3 of 3 on each test account before the change of modes |
| 10.3 | Scripting read backend, chosen when Mail's index is unreadable; the live read and write checks run on both read paths | done | `scriptmail.py` merged; chosen when the index cannot be opened or with `MAILGATE_READ_PATH=scripts`; Gmail accounts whose rule needs labels are left out (186b848); handle-length bug found live and fixed; page of 50 measured at about 10 s on a 4,183-message inbox and 135-196 s on the 86,525-message one; live read 7 of 7 and live write 6 of 6 on both test accounts through scripts; Gmail All Mail withheld on this path (audit) |
| 10.4 | Setup, installer and `doctor` name the program macOS checks for Full Disk Access and open the right Settings pane | done | First built with Full Disk Access optional (13401b9), then made a setup step again on Pablo's decision (ce04e56): `mailgate access`, installer step 3, doctor row, settings page section titled Full Disk Access |
| 10.5 | Cleaner settings page, checked in the browser with Pablo | done | grouped inset cards, light and dark, mailbox tree with group rows for `[Gmail]` (merge d623825); screenshots looked at in light, dark and 760 px; approved by Pablo on 3 Dec |
| 10.6 | Live checks: reads through scripts on both test accounts; the four send options on both (Pablo clicks); the Claude desktop app with Python's Full Disk Access switched off | done | live send 7 of 7 on the Gmail and IMAP test accounts with Pablo (cancel, confirm, open in Mail, without asking, off, stricter trusted list, trash); settings page approved by Pablo; Claude desktop app with python3.12's Full Disk Access off read through scripts and reported it in mail_policy | Pablo |
| 10.7 | README and design updated; independent review of the new parts, including a review by Codex | done | README and design updated, including Full Disk Access as a setup step again; Claude and Codex reviews of phase 10, findings fixed (`program/AUDIT-2026-12-03.md`) |

### Phase 8: signed helper (later)

| # | Step | State | Evidence |
|---|---|---|---|
| 8.1 | Minimal signed helper started by launchd: does it receive its own Automation consent for Mail? | blocked | Pablo clicks the consent prompt |
| 8.2 | Compiled helper takes over script execution and the policy, checked against the fixture vectors | todo | |

### Phase 9: ChatGPT (later)

| # | Step | State | Evidence |
|---|---|---|---|
| 9.1 | Test OpenAI's Secure MCP Tunnel wrapping the stdio server with a real ChatGPT account | blocked | a ChatGPT account on the right plan |

## What only Pablo can do

| Needed for | What | State |
|---|---|---|
| Steps 3.4, 5.3, 0.4, 4.4 | One sitting at the Mac: send rerun on both test accounts, settings page, Claude desktop app | done 3 Dec |
| Step 10.6 | A second sitting for the new send options and the desktop app without Full Disk Access | done 3 Dec |
| Housekeeping | The Claude desktop app runs mailgate as the released 0.1.4 desktop extension (read-only profile); Full Disk Access and Mail control are on for the extension's Python under the app's `uv-runtime` folder, and Homebrew's `python3.12` keeps its grant for the config-file route. The first, pre-fix run of the extension left a Mail control grant for Homebrew's `uv` (Automation); Pablo switched it off on 3 Dec | done 3 Dec |
| Step 7.4 | Access to the first user's Mac for the install | waiting |
| Housekeeping | Desktop-folder grants (Files & Folders) from the extension tests of 3 Dec: Homebrew's `uv` switched off in System Settings, and the row of a deleted scratch Python under `/private/tmp` (not listed in System Settings) deleted from the user privacy database after a backup, both on Pablo's word. `uv`'s downloaded Python keeps its grant, because the repository's environment runs on it and the macOS restart test runs it with its own responsibility inside the Desktop folder | done 4 Dec |
| Step 8.1 | Click the macOS consent prompt for the signed helper; decide on the paid Apple Developer Program (99 USD per year) for distribution | later |
| Step 9.1 | A ChatGPT account on the plan the first user has | later |
| Housekeeping | Each live write run on Gmail adds one label `mailgate-test/moved-<time>` (a Gmail message keeps every label and scripts cannot remove one) and leaves its draft and reply draft in Drafts; remove them now and then. Mail's scripting refuses to delete a mailbox, but its Mailbox menu can be driven through System Events, which is how the 19 old test mailboxes were deleted on 3 Dec, after test drafts and the step 0.3 spike messages went to Trash. Decide on the plaintext GitLab token in the Codex config | waiting |

## Design

The full design is in the approved plan, and step 0.5 moved it into `docs/design.md`. Its main points are these:

- **Parts.** The policy module (`policy`) loads a validated file and makes decisions as pure functions. Every call
  passes through one gate (`gate`), which authorises it, resolves its handles, filters its results and writes it to
  the audit log. Mail operations sit behind an interface (`backend`), implemented by scripts, by an in-memory fake
  for tests and later by a helper or an index reader. The sanitiser (`sanitize`) returns plain text, with remote
  images and hidden text removed and the length capped. Confirmation (`confirm`) uses a native macOS dialog, and a
  timeout counts as no. The audit log (`audit`) records every call, and the journal (`journal`) records the state
  before each change so that moves and flags can be undone. The tools, the command line and the settings page are
  `tools`, `cli` and `settings`.
- **Capabilities.** A policy grants capabilities by name: `read`; `save`, which writes attachments into one named
  folder; `flag`; `organize`, which moves messages and creates mailboxes; `draft`; `send`; and `trash`. The
  `mail_policy` tool is always present and reports what is allowed. The first version has no tool for permanent
  deletion, emptying the Trash, Mail rules or exporting a whole mailbox.
- **Presets.** The ready-made presets are Read only; Read and draft; Assistant, which grants read, flag, organise,
  draft and save; and Full, which grants everything and confirms each send.
- **Send modes.** In `draft_only` mode, the default, there is no send tool. In `confirm` mode a native dialog asks
  about every send. In `allowlist` mode a send whose recipients match the policy's patterns goes through, and any
  other send asks. An hourly cap applies in every mode, and in Claude Code the send and trash tools also force a
  prompt.
- **Scope.** Accounts the policy does not list are invisible. Inside a listed account, mailboxes are made visible
  either as "all except" a list or as "only" a list. Handles are checked again on every use, and a search that names
  no account covers only the visible scope.
- **Profiles.** A policy can hold named profiles, selected with `--profile`, and a ceiling set at file level applies
  to all of them. The separation between profiles is only a convenience, because a client with a shell can pick
  another profile.
- **Scripts.** The scripts are fixed files, and values reach them only as arguments.

What each level enforces:

| Client | Plugin-style gateway (first version) | With the signed helper (phase 8) |
|---|---|---|
| Claude desktop app | Tiers, scope, send rules and confirmation are enforced, because the agent has no shell. The Mail consent belongs to the Claude app, so another installed extension that runs scripts would share it; `mailgate doctor` lists such extensions. | Same, and the consent belongs to the helper only. |
| Claude Code, Codex | Forbidden tools are absent and scope is enforced inside the gateway, which stops mistakes. An agent steered by a malicious mail can still run its own `osascript`, edit the policy file or read the mail files, because the terminal holds the Mail consent and Full Disk Access. | `osascript` from the terminal is refused once the terminal's Mail consent is removed, and the policy lives with the helper. Reading mail files through Full Disk Access and clicking through computer-use tools stay open until those permissions are removed too. |
| ChatGPT | Not supported. | Depends on the tunnel test (phase 9). |

## Findings to carry forward

### The Apple Mail plugin in common use

The plugin in common use is `apple-mail-mcp` 3.1.2 by Patrick Freyer (MIT licence,
github.com/patrickfreyer/apple-mail-mcp; the upstream repository was at 3.4.0 on 2 Dec 2026). It is a Python
server of about 5,900 lines that builds AppleScript as text and pipes it to `osascript -`. It exposes 26 tools, and
every tool takes the account and mailbox as free text. Its `--read-only` flag removes only three send tools, so
drafts, moves, deletes, exports and attachment saves remain available. In 3.1.2 the guard on sending a draft reads a
value copied at import time, and from reading the code it never fires; upstream fixed this in 3.4.0. mailgate must
not copy the following behaviour of the plugin:

- Compose and reply send by default and forward always sends, while the caps and `dry_run` are arguments the agent
  sets itself.
- Reply, forward, draft send, delete and attachment save act on the first message whose subject contains a keyword,
  so a loose keyword picks the wrong message.
- Sending, replying and forwarding in HTML go through the clipboard and send keystrokes to whichever app is in front.
- One draft tool writes a file to any path the user can write.
- One listing tool ignores its account argument in text mode and walks every account.

### macOS consent

macOS records Automation consent, the permission for one app to control another, for each pair of controlling app
and target app. A process started from a terminal acts under the terminal's consent, so to macOS a server started by
the client and any `osascript` the agent runs from its shell are the same caller. Mail's scripting dictionary has no
access group that allows reading without sending, which means macOS alone cannot express a read-only grant. Reading
`~/Library/Mail` needs Full Disk Access, which terminals used by developers often hold. A helper started by launchd
with its own bundle identifier is reported to receive its own consent. The evidence is forum and blog posts and the
project `dastrobu/mail-mcp`, which relies on it in practice; Apple does not document it. Inside such a helper,
scripts must run through NSAppleScript, because macOS may attribute a spawned `osascript` to another app. The helper
must also be a compiled binary, because consent given to a general interpreter would serve any script handed to it.

### Existing tools and official connectors

No Apple Mail MCP server found in the research combines action tiers with an account and mailbox scope, none has a
recipient allow-list, and all of them keep their policy where the agent's shell can edit it. The closest are
`sweetrb/apple-mail-mcp`, with the modes `full`, `no_send` and `read_only`; `s-morgan-jeffries/apple-mail-fast-mcp`,
with a read-only flag and confirmation forms for send and delete; and `0xalexb/apple-mail-mcp`, which denies every
mailbox until it is listed and has no draft or send. Another server, `imdinu/apple-mail-mcp`, reads Mail's index
database directly and reports about 5 ms to list 50 messages on a 73,000-message store.

Users already know permission tiers from Gmail (`readonly`, `metadata`, `compose`, `send`, `modify`, full access)
and from Microsoft Graph (Mail.Read, Mail.ReadWrite for drafts and organising, Mail.Send). Graph keeps drafting
separate from sending, while Gmail does not, and neither offers a scope limited to particular folders.

### Clients

| Client | Reaches a server on the Mac | Useful for enforcement |
|---|---|---|
| Claude Code | Yes, stdio or local HTTP | `_meta["anthropic/requiresUserInteraction"]: true` forces a prompt on every call of a tool, even in auto mode. Permission rules match tool names, not arguments. |
| Codex CLI | Yes, stdio or HTTP | Per-server tool lists; an approval mode that prompts for tools not marked read-only. |
| Claude desktop app | Yes, stdio via `claude_desktop_config.json` or a `.mcpb` extension | Support for confirmation forms is unconfirmed. |
| ChatGPT | No, remote servers only | Write actions need a Business, Enterprise or Edu plan. OpenAI's Secure MCP Tunnel can wrap a stdio server from the Mac; plan eligibility is not published. |
| claude.ai web and mobile | No, public HTTPS only | Out of scope. |

### Threats

An agent that holds private data, reads untrusted content and has a way to send data out can be steered by an email
into leaking that data. This combination is known as the lethal trifecta, and EchoLeak (CVE-2025-32711) and
ShadowLeak are real attacks of this kind against mail assistants. Taking away the send tool leaves other outbound
paths open, because forwarding rules, attachment export, other messaging tools and web fetches can also carry data
out. The controls mailgate adopts are these: tools are removed instead of relying on prompts, drafting replaces
sending by default, the server enforces a recipient allow-list, irreversible actions need approval outside the
model, accounts and mailboxes outside the scope are hidden, mail is returned as plain text with remote images
stripped, and calls go to an audit log.

### Read speed through AppleScript

The table gives the time Mail's scripting took to answer each query, measured through `osascript` on the development
Mac (macOS 15.6, six accounts) on 2 Dec 2026:

| Query | 4,183-message IMAP inbox | 86,525-message Gmail inbox |
|---|---|---|
| Count messages of every inbox (six accounts together) | 59 s in total | |
| Subject, date and id of the newest 50 messages | 2.9 s | no answer in 100 s |
| One message by id (`whose id is`) | 0.33 s | no answer in 100 s |
| Count by subject (`whose subject contains`) | 0.96 s | no answer in 100 s |
| Count received in the last 7 days | 1.35 s | 97 s, returned 0 |

The failures on the large inbox in that table ran right after a walk of every mailbox. The walk was stopped at 90 s
on the caller's side but kept running inside Mail, which answers script requests one at a time. The next table
repeats the queries one at a time on an idle Mail (step 0.2, same day):

| Query, through scripts | 4,183-message IMAP inbox | 86,525-message Gmail inbox |
|---|---|---|
| Id of the newest message | 0.53 s | 28.4 s first, 1.95 s repeated |
| Id, subject and date of the newest 50 | 2.66 s | 43.4 s, then 41.9 s |
| One message by id (`whose id is`) | 0.27 s | not repeated |
| Body of one message by direct reference (`«class mssg» id N of mailbox`) | 0.27 s | 1.1-1.2 s |

The next table gives the same questions asked of Mail's index database (`~/Library/Mail/V10/MailData/Envelope Index`,
a SQLite file opened read-only), timed from the shell with `sqlite3`:

| Query, through the index | Time | Rows |
|---|---|---|
| Newest 50 of the large inbox with subject, sender, read and flagged state | 0.051 s | 50 |
| Newest 50 of the small inbox, same columns | 0.056 s | 50 |
| Large inbox, subject contains a word | 0.30 s | 7 |
| Large inbox, sender contains a word | 0.068 s | 1,191 |
| Every mailbox of every account (133,282 messages), subject contains a word | 0.19 s | 397 |
| One message by row id with its mailbox | 0.040 s | 1 |

### Read path

- The id a script sees for a message (`id of message`) is the same as that message's row id in the index's
  `messages` table, checked on four messages in two accounts. A handle found through the index therefore addresses
  the same message in a script.
- Each mailbox is a row of `mailboxes` with a URL of the form `imap://<account UUID>/<mailbox path>`, where the path
  is URL-encoded.
- Gmail stores mail differently. A Gmail message lives in the All Mail mailbox (`[Gmail]/Tutti i messaggi` in an
  Italian setup), and its membership of INBOX or of any other label is a row (message, mailbox) in `labels`. Gmail
  label mailboxes have `source` set to the All Mail mailbox. Other IMAP accounts store the mailbox directly in
  `messages.mailbox`. Listing a mailbox M therefore means listing the messages whose mailbox is M or that carry the
  label M.
- A script that reads one Gmail message must address it in All Mail. Addressing it through INBOX makes Mail resolve
  the whole inbox first, which is what made script reads on the large inbox slow.
- The message file is at `<account UUID>/<mailbox path>.mbox/<store UUID>/Data/<digits of id div 1000, reversed,
  one per folder>/Messages/<id>.emlx`, or at `<id>.partial.emlx` when the attachments were not downloaded.
- Reading the index and the message files needs Full Disk Access for the process that reads them. Pablo chose
  (2 Dec) to require it rather than build a slow script path for listing; see Decisions.
- Dates in `messages.date_received` are Unix seconds.

The read path chosen as a default, and recorded in the Decisions table, works as follows. Listing, search and
threads come from the index, message bodies come from the message files where Full Disk Access is held and from
scripts otherwise, and every change goes through scripts. Phase 6, fast reads from the index, therefore moves into
phase 1.

### Scripts

JavaScript for Automation (JXA) and AppleScript read one message equally fast: 0.17 s against 0.27 s on the small
inbox, and 1.0-1.4 s against 1.1-1.2 s on the large one. JXA returns JSON through `JSON.stringify` and takes values
through `function run(argv)`. Given a hostile argument (`x" & do shell script "…`), JXA treated it as a plain account
name that did not exist. AppleScript has pitfalls with Mail. Mail's dictionary has a property named `message id`, so
the reference form `message id N` does not compile inside a Mail `tell` block, while the raw class `«class mssg» id N`
works. List items returned by Mail are references, which must be read by index before they are converted to text.

The default decision is to write scripts in JXA. A script may be AppleScript where JXA has a known defect for that
Mail operation, with composing to recipients the likely case, and in either language values reach the script only
through `argv`.

### Sending from the test account

The first two self-addressed test messages stayed in the Outbox, and Mail moved them to Drafts; Pablo then fixed the
account. After the fix, a third send left the Outbox within 10 s and arrived after about 30 s. The account's
outgoing server still reports `authentication: none` to scripts, so that value does not show whether an account can
send, and `mailgate doctor` must not rely on it. Four copies of the failed attempts remain in the test account's
Drafts.

### Moves on Gmail

A script moved the test message (row 153852, in All Mail with the labels INBOX and Important) from INBOX to a new
mailbox, `mailgate-test`. The message kept its row id and gained the label `mailgate-test`, but it also kept the
INBOX label: more than two minutes later, both the index and the script's view of the inbox still showed it there.
On Gmail a scripted move therefore behaved like adding a label. Whether Mail removes the INBOX label later, and
whether a move addressed through All Mail behaves differently, is still unknown. For that reason the move tool must
check the index after a move and report what actually happened.

Every copy of one RFC message has the same value in the index's `global_message_id` column, as a sent copy and its
received copy showed. That value therefore identifies a message across mailboxes and accounts, and handles carry it
together with the row id.

### Changing Mail: what the live checks showed (2 Dec 2026)

- **Gmail moves add labels.** A scripted move of a Gmail message, addressed through its source label, added the
  target label and kept the source (three times). Mail's scripting has no command that removes a Gmail label
  without moving the message to Trash, so `mail_move` reports "added to X and still in Y" and leaves removal to
  the person. A new label reached the index between 0.4 s and about 60 s after the move.
- **Empty mailboxes are not in the index.** A mailbox appears in `mailboxes` only once it holds a message, and
  Mail's `source` column (the All Mail link of a Gmail label) is not set on labels created by script, nor on Gmail's
  Spam, Trash and Drafts. The mailbox list now comes from Mail, and a Gmail mailbox filter matches direct rows and
  labels.
- **Drafts.** A saved draft gets flag bit 64 and, on Gmail, a row in Drafts plus a row in All Mail. Mail stores a
  draft's text in the HTML part and leaves the text part empty. Mail's `reply` and `forward` commands save nothing
  unless a window opens, so mailgate writes reply and forward drafts itself.
- **Subject prefixes.** The index keeps `Re: ` and `Fwd: ` in `messages.subject_prefix`, apart from the subject.
- **Sender of a scripted send.** The self-addressed spike message of step 0.3, created with the test account as
  `sender`, left from the iCloud address of the development Mac's owner (its Sent copy and its From say so). Drafts
  created by `draft.applescript` carry the test account as sender. Phase 3 must check the From of every test send
  before trusting a send path.

### Drafts and sends through visible compose windows (2 Dec 2026, evening)

A draft composed in a hidden window (`visible:false`) never reached the Aruba account's Drafts (seven tries), and
Mail cannot close a hidden outgoing message: each draft or send left one open until Mail quit (18 after the day's
tests, cleared when Mail restarted). The same draft composed in a visible window saved to Aruba's Drafts at once,
with Mail's draft marker, and closed cleanly. The draft and send scripts now use a visible compose window, which
shows for about a second per draft. After a full live write run on both test accounts, Mail had no open compose
message. Whether the hidden-window failure on Aruba came from the hidden window or from Mail's state before the
restart was not separated; the visible window is kept for both reasons.

Pablo asked to follow the original Apple Mail connector's approach (Mail's scripting) rather than handle account
passwords; that connector also composes through Mail and opens visible windows for reply, forward and formatted
mail. Mail's own passwords for Internet Accounts are not in the Keychain items other programs can read (no item for
the Aruba servers), so direct IMAP and SMTP would have needed the person to type the password.

### Which program macOS checks

The Claude desktop app starts a local MCP server through its helper `Contents/Helpers/disclaimer`, which hands
macOS's privacy responsibility to the server process. For mailgate that process is the Python interpreter of its
virtual environment, Homebrew's `python3.12` on the development Mac. On 3 Dec macOS's privacy database showed it
plainly: Full Disk Access switched on for Claude at 08:41 changed nothing, while a `python3.12` entry had appeared at
08:38, at mailgate's first read attempt, switched off. After Pablo switched that entry on, the reads worked, and the
first draft raised macOS's prompt for `python3.12` to control Mail. Both grants therefore belong to the interpreter,
which serves any script it runs. From a terminal the same checks fall on the terminal app instead. This is why phase
10 makes Mail scripting the default (only the Automation prompt, which macOS raises by itself), and it bears on step
8.1: a helper of mailgate's own would hold both grants under its own name.

### Script reads on a very large inbox (3 Dec 2026)

On the 86,525-message Gmail test inbox, one request for one field of a range of messages took between 2 s and
71 s in two runs a few minutes apart (around 10:15Z): 50 ids took 71 s and then 37 s, 3 ids took 2.0 s and then
22.7 s, and the properties of a single message took 1.9 s and then 31 s. The cost followed Mail's state more than
the size of the range, so smaller pages are not a reliable remedy, and a listing page (eight requests) took
135-196 s earlier the same day. The cause is not established; Mail syncing that inbox in the background is one
candidate. On mailboxes of a few thousand messages a page takes about 10 s. The scripting path is therefore usable
for small and medium accounts and not for an inbox of this size, which needs fast reads.

### Gmail mailbox names in scripts

On Gmail and on Aruba, Mail's scripting returns an account's mailboxes as one flat list of short names: Gmail's
Drafts comes back as `Bozze` although it sits inside `[Gmail]`, and nested folders appear once at the top and once
under their parent. Mail's index and `mailboxes.byName` both use the full path (`[Gmail]/Bozze`; the short name is
refused). Until 3 Dec, `scripts/mailboxes.js` reported the short names, so setup and the settings page wrote them
into policies. A rule "only Bozze" then hid Gmail's Drafts (it failed closed), and setup's default rule "all except
Spam, Cestino" left Gmail's Spam and Trash visible (it failed open). The script now builds each path from the
mailbox's chain of containers, a short name in an older policy still covers the `[Gmail]/` mailbox of that name, and
`mailgate doctor` warns about policy names that match no mailbox. All six accounts of the development Mac (iCloud,
three Gmail, two IMAP) now list exactly the names the index uses.

### Mailbox names on servers that nest folders in the inbox

Aruba keeps every folder inside the inbox. Mail's index stores those folders as `INBOX/Trash`, `INBOX/Sent`, while
Mail shows `Trash` and `Sent` and its scripts only know those names. The first live read check's finding ("only
INBOX" showed `INBOX/TRASH`) came from this. mailgate now detects the prefix per account by comparing the index
with Mail's own mailbox list and uses Mail's names in the policy, in answers and in scripts; the index names stay
internal for finding message files.

### Patterns reused from the author's other tools

- Every request passes through a single gate that fails closed. The configuration rejects unknown keys, and the
  policy is read again when its file changes. A journal is written and synced before each write, and files are
  written atomically under a lock. A `tool()` wrapper turns expected errors into readable refusals, and tests run on
  an in-memory fake.
- Text that came from outside goes into fields named `*_untrusted`, so the agent reads mail content as data.
- A tree check runs before every push, and an audit file is produced before every release.

## Open items

- Why the spike send of step 0.3 left from the iCloud address is unknown. Pablo signed the test account in to
  Google again after the stuck sends and changed no outgoing server; mailgate's own send of step 3.4 left from the
  right address. Candidate explanations: Mail's state before the new sign-in, or the spike script's sender value.
  `mail_send` reports any mismatch, so a recurrence shows in its answer.
- The live send of step 3.4 was seen in the test account's Sent (right From) but not in its inbox within two
  minutes. Gmail may file self-addressed mail under Sent only; not checked further.
- The settings page's activity table is headed "When (UTC)" but shows the audit log's local time (the log stamps local time with its offset). Fix with the next release.
- `src/mailgate/panel.py` states in two comments that the Claude app does not pass a tool result's `_meta` to the panel; what was observed is only that no key arrived that way. Reword with the next release, so the released code and main stay the same until then.

- From the audit, one question is still to check on live Mail: whether Mail matches mailbox names without regard to
  letter case. The other two were checked on 2 December: Gmail Trash and Spam rows carry no user-label links (none of
  199), and Claude Code stops a pre-approved `mail_trash` call for the person's answer.

- `mail_send` sends the draft's cleaned text, the same text the dialog shows, so invisible joiners (in joined emoji,
  and the zero-width non-joiner some scripts need) are removed from what is sent.

## Open questions

None at the moment.

## Log

- 4 Dec 2026: v0.1.4 released with the settings panel inside the Claude desktop app (step 7.7).
- 4 Dec 2026: the extension's launch on v0.1.3 was reproduced from the shell with the `uv` the app downloads (0.9.7) and the Python that `uv` downloaded. The install, the disclaimed restart and the tool listing passed; the first Mail call was not made.
- 4 Dec 2026: v0.1.3 released with the extension attached (step 7.6), after the update checked in the app.
- 4 Dec 2026: audit after v0.1.2 (`program/AUDIT-2026-12-04.md`): the restart leaves the server closed on any exception, `--rev` must name a commit, the README describes the closed state and the release steps, and stale STATUS rows are corrected.
- 4 Dec 2026: v0.1.2 released with the desktop extension attached (step 7.5), after the update path passed in the app on the development Mac.
- 3 Dec 2026, late evening: audit of the extension work with a Claude reviewer and Codex (`program/AUDIT-2026-12-03c.md`); the restart now executes the server again in place, the bundle is built from a git commit, and the review's other findings are fixed. On Pablo's choice a failed restart leaves the server closed (only `mail_policy`) instead of carrying on under `uv`. v0.1.2 follows (step 7.5).
- 3 Dec 2026, evening: desktop extension (step 4.4) built and checked live in the Claude desktop app; on Pablo's choice it restarts itself disclaimed so macOS checks its own Python. The development Mac's desktop app now runs the extension; its old config entry is backed up in `~/.local/state/mailgate`.
- 3 Dec 2026: v0.1.1 released with the audit fixes, on Pablo's word.
- 3 Dec 2026, after the release: full audit of the work against every request (`program/AUDIT-2026-12-03b.md`).

- 3 Dec 2026: last live checks with Pablo (send rerun on both test accounts, settings page, Claude desktop app), all
  passed after two fixes; Gmail mailbox names fixed, including a fail-open in setup's default rule; Pablo decided the
  send options, scripting-first access and a settings redesign before the release (phase 10).

- 2 Dec 2026: an audit covered the installed plugin, the macOS consent records and the author's own MCP tools, and
  online research covered existing servers, official connectors, client connectivity, gateways and threats. The
  decisions were taken with Pablo, the plan was approved and the repository was created.
