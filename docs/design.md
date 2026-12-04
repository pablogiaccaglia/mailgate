# mailgate design

mailgate is an MCP server that sits between an AI agent and Apple Mail on a Mac. The mailbox owner writes a
policy that says which actions the agent may take and on which accounts and mailboxes, and mailgate offers the
agent only those actions, on only those messages. How firmly that holds depends on how mailgate is installed,
which [What each installation level guarantees](#what-each-installation-level-guarantees) sets out. The
measurements behind the choice of read path are in `program/STATUS.md`, section "Findings to carry forward".

## Contents

- [Parts](#parts)
- [Policy](#policy)
- [Which messages an agent can see](#which-messages-an-agent-can-see)
- [Message handles](#message-handles)
- [Reading Mail](#reading-mail)
- [Changing Mail](#changing-mail)
- [Tools](#tools)
- [The settings panel in the Claude desktop app](#the-settings-panel-in-the-claude-desktop-app)
- [Sending](#sending)
- [What mail content looks like to the agent](#what-mail-content-looks-like-to-the-agent)
- [Audit log and journal](#audit-log-and-journal)
- [What each installation level guarantees](#what-each-installation-level-guarantees)

## Parts

Every request from the agent follows the same path. The MCP server receives the tool call, the gate checks it
against the policy, the backend reads or changes Mail, and the gate filters the result before it goes back to
the agent. No tool can reach the backend without going through the gate. The table lists each part with what it
takes in, what it produces and what it does.

| Part | Input | Output | Job |
|---|---|---|---|
| `policy` | the policy file | a validated `Policy` object, or an error | Parse, validate (unknown keys and values are errors), and answer "may profile P do capability C on mailbox M of account A". Pure functions, no I/O apart from reading the file. |
| `gate` | a tool call and the active profile | a decision, the resolved targets, the filtered result | Authorise, resolve handles to messages, re-check the scope of every message, drop results outside the scope. |
| `index` | queries from the gate | rows | Read Mail's index database (`Envelope Index`) read-only. |
| `scripts` | an operation name and arguments | a JSON record | Run one fixed JavaScript for Automation or AppleScript file against Mail with the values as arguments. |
| `backend` | operations such as `list`, `search`, `get`, `move` | records | Combine `index`, message files and `scripts`; a fake backend replaces all three in tests. |
| `sanitize` | a raw message | plain text fields | Render the HTML part (the text part when there is none) to text without hidden text, scripts, images or link targets, strip invisible characters, cap the length. |
| `confirm` | a summary of the action | yes or no | Show a native macOS dialog; a timeout counts as no. |
| `audit`, `journal` | decisions and changes | lines in two files | Log every call; record the state before every change so it can be undone. |
| `server` | the policy and the profile name | the MCP tool list | Register only the tools the profile can use, wrap each one so expected errors become readable refusals, and write the audit line of every call. |
| `panel` | the settings page and the owner's choices | the settings panel inside the Claude desktop app | For the desktop extension only: offer `mail_settings`, serve the settings page as an MCP Apps panel and save through the settings page's own code (see [The settings panel in the Claude desktop app](#the-settings-panel-in-the-claude-desktop-app)). |
| `disclaim` | the server's own command line | the same process, executed again, or the reason it could not be | For the desktop extension only: execute the server again in place with responsibility disclaimed, so macOS checks mailgate's Python instead of `uv`; on failure the server offers only `mail_policy` (see [Why there are two](#why-there-are-two)). |

## Policy

The policy is stored at `~/.config/mailgate/policy.json` (mode 600). It is JSON for two reasons: the people who
edit it by hand also edit the configuration of other agent tools, and the settings screen and the command line
can write it without extra dependencies. mailgate reads the file again whenever it changes.

```json
{
  "version": 1,
  "accounts": {
    "Work": {
      "uuid": "6F1C2A3B-0000-4000-8000-000000000001",
      "max": ["read", "flag", "organize", "draft", "send", "save"]
    },
    "Personal": {
      "uuid": "6F1C2A3B-0000-4000-8000-000000000002",
      "max": ["read"]
    }
  },
  "default_profile": "assistant",
  "profiles": {
    "assistant": {
      "accounts": {
        "Work": {
          "capabilities": ["read", "flag", "organize", "draft"],
          "mailboxes": {"mode": "all_except", "names": ["Junk", "HR"]},
          "overrides": {"Clients/ACME": ["read"]}
        },
        "Personal": {
          "capabilities": ["read"],
          "mailboxes": {"mode": "only", "names": ["INBOX"]}
        }
      },
      "send": {"mode": "off"}
    },
    "reader": {
      "accounts": {"Work": {"capabilities": ["read"], "mailboxes": {"mode": "only", "names": ["INBOX"]}}},
      "send": {"mode": "off"}
    }
  },
  "save_folder": "~/Downloads/mailgate",
  "limits": {"page_size": 25, "max_page_size": 100, "max_body_chars": 20000, "sends_per_hour": 10}
}
```

The policy has two layers. The top-level `accounts` block sets the ceiling. It names every account an agent may
ever see, pins each one to the identifier Mail gives it (`uuid`), and lists the most any profile may do on that
account (`max`). The `profiles` block holds named profiles; a client chooses one with `--profile`, and
`default_profile` applies when it does not. A profile can only narrow the ceiling, so a profile that names a
capability outside `max` makes the policy invalid, and mailgate does not quietly drop the extra capability.

The policy names accounts the way Mail shows them to people, because those are the names the owner knows. The
`uuid` is the identifier Mail uses internally, and it stays the same when an account is renamed. Every account must
carry it: without it, a different account that later took the same name would become visible. `mailgate setup` and
the settings page write it, and `mailgate policy pin` fills it into a hand-written policy. If an account named in
the policy is missing from Mail, or its identifier does not match `uuid`, mailgate treats the account as unknown;
two Mail accounts with the same name are both left out.

Inside a profile, `mailboxes` says which of the account's mailboxes are visible, either as `all_except` a list
of names or as `only` a list of names. Names are mailbox paths as Mail shows them, with `/` between levels (`Clients/ACME`), and a name covers
the mailboxes below it. Some IMAP servers (Aruba among them) keep every folder inside the inbox, and Mail's index
records that prefix (`INBOX/Trash`) while Mail shows `Trash`; mailgate uses Mail's names, so the policy says `Trash`. `INBOX` names the inbox whatever its letter case, and covers only the inbox: some IMAP
servers keep every folder under it (`INBOX/Sent`, `INBOX/Trash`), so a child of the inbox is listed by its full
path. A profile can also give a single mailbox its own capability set in `overrides`. For messages in that mailbox,
the set replaces the account's set, and it must stay within `max`.

**Failing closed.** If the policy file is missing or unreadable, or if it contains an unknown key, an unknown
capability, an account without `uuid`, a profile that exceeds `max`, or an unknown `version`, the server registers
only `mail_policy`. The same holds when a file that was valid becomes unusable while the server runs: no earlier
policy stays in force. `mail_policy` then tells the agent only that the policy cannot be used, because the reason
can name accounts and profiles outside the active one; `mailgate doctor` gives the reason. An account that the policy names but Mail does not have is handled
differently. mailgate ignores that account, reports it through `mail_policy` and `mailgate doctor`, and applies
the rest of the policy.

**Capabilities.**

| Capability | Allows |
|---|---|
| `read` | Listing accounts and mailboxes in scope, searching, reading messages and threads, listing attachments |
| `save` | Saving an attachment of a readable message into `save_folder` |
| `flag` | Marking read or unread, flagging or unflagging |
| `organize` | Moving a message between two mailboxes where `organize` is granted; creating a mailbox inside a visible one |
| `draft` | Creating drafts, reply drafts and forward drafts; listing the account's drafts |
| `send` | Sending, under the rules of [Sending](#sending) |
| `trash` | Moving a message to the account's Trash |

Every capability other than `read` requires `read` on the same message, because an agent cannot act on a message
it cannot see. Permanent deletion, emptying the Trash, Mail rules and exporting whole mailboxes have no
capability and no tool, so no policy can grant them.

**Presets.** The settings screen and `mailgate setup` offer four presets that fill in `capabilities`. The table
sets each one beside the Gmail or Microsoft permission it resembles:

| Preset | Capabilities | Comparable to |
|---|---|---|
| Read only | `read` | Gmail `gmail.readonly`, Microsoft `Mail.Read` |
| Read and draft | `read`, `draft` | Microsoft `Mail.ReadWrite` without organising |
| Assistant | `read`, `flag`, `organize`, `draft`, `save` | Microsoft `Mail.ReadWrite` |
| Full | all seven, with `send` in mode `confirm` | Gmail `gmail.modify` with confirmed sending |

## Which messages an agent can see

A profile can see a message when the message's account is listed in the profile and every mailbox the message
belongs to is visible. The profile's capabilities on that message are the ones common to the capability sets of
all those mailboxes. The rule requires every mailbox to be visible, and one visible mailbox is not enough, so
hiding a mailbox hides its messages even when they also sit in a visible one.

Which mailboxes a message belongs to depends on the kind of account:

- **IMAP, iCloud and Exchange accounts.** A message in one of these accounts is in exactly one mailbox.
- **Gmail.** Gmail stores each message once, in All Mail, and expresses folders as labels. Mail mirrors this:
  the message row sits in All Mail, and each label is a separate link. Gmail's own labels (Important, Starred,
  Sent, Drafts, Spam, Trash) live in the same parent folder as All Mail, `[Gmail]/` or `[Google Mail]/` in
  whatever language the account uses, while INBOX and the user's labels live outside it. mailgate uses that
  position, not the translated names, to tell the two apart. A Gmail message belongs to its INBOX and user
  labels; when it has none, to its Gmail labels; when it has none of those either (archived), to All Mail.

Gmail adds Important to about one inbox message in twenty (4,894 of 89,107 inbox messages across the two Gmail
accounts on the development Mac carry a second label, almost all Important). Counting Important as a mailbox
would make a policy of "only INBOX" hide all of them, which is why Gmail's own labels count only for messages
that have no other label. Worked cases for a profile on a Gmail account:

| Message labels | Policy mailboxes | Belongs to | Visible |
|---|---|---|---|
| INBOX, Important | only INBOX | INBOX | yes |
| INBOX, Medical | all except Medical | INBOX, Medical | no: Medical is hidden |
| INBOX, mailgate-test | only mailgate-test | INBOX, mailgate-test | no: INBOX is hidden |
| Important | only INBOX | Important | no |
| Spam | all except Spam | Spam | no |
| none (archived) | all except All Mail | All Mail | no |

A search that names no account covers the visible scope of every account the profile lists, and never the whole
of Mail's store.

## Message handles

Tools never pick a message by its subject or sender. The search, listing and thread tools return a handle for
each message, and every other tool takes handles as input. A handle is a short string of the form
`m1-<row>-<gid>`. In it, `row` is the message's row id in Mail's index, the same number scripts see as the
message `id`, and `gid` is the index's global message id, which every copy of the same RFC message shares. On the
scripting path, which has no global id, `gid` is a number derived from the message's RFC `Message-ID` header; it
serves the same purpose, telling a reused row id apart from the message the handle was made for. Handles from one
path do not resolve on the other.

The gate resolves a handle again every time it is used. It reads the row, checks that the row's `gid` matches,
recomputes the message's mailboxes and checks the scope again. A handle the agent invented or edited either
resolves to nothing or resolves to a message that goes through the same scope check as any other, so forging a
handle gives the agent no extra access. A handle is never followed to another row with the same `gid`: whether
such a follow succeeded would tell an agent which rows exist in hidden accounts. A move that gives a message a new
row returns its new handle instead.

## Reading Mail

mailgate has two read paths and picks one when it starts. It reads Mail's index database when it can open it,
and Mail's scripting otherwise. Both answer the same tools under the same policy, but the scripting path is slower,
searches less and supports fewer mailbox rules on Gmail, as the sections below explain. `mail_policy` tells the agent
which path is in use and what that path can search, and `mailgate doctor` tells the owner. Setting the environment
variable `MAILGATE_READ_PATH=scripts` forces the scripting path, which the live tests use on a Mac where the index is
readable.

### Why there are two

The index is fast: on the development Mac a page of 50 messages from an 86,525-message inbox takes 0.05 s from the
index and, through scripts, between 42 s (one field per message, step 0.2 on 2 Dec 2026) and 135-196 s (the eight
fields a listing needs, 3 Dec 2026). But `~/Library/Mail` is protected by macOS, and reading it needs Full Disk Access
for whichever program macOS holds responsible for mailgate. From a terminal that is the terminal app. From the
Claude desktop app it is the Python interpreter that runs mailgate, because the app starts local servers through a
helper (`disclaimer`) that hands that responsibility to the server process. Either way the owner has to find an
unfamiliar item in System Settings and switch it on, and the grant covers far more than mailgate. Mail's scripting
needs only the Automation consent, which macOS asks for by itself the first time mailgate talks to Mail, with one
Allow button. That is the same permission the Apple Mail connectors in common use rely on, but on a large mailbox
the scripting path is too slow to use: a page took two to three minutes on the 86,525-message inbox, with single
requests varying between 2 s and 71 s. Full Disk Access is therefore a setup step: the installer runs
`mailgate access`, which names the program macOS checks (for the desktop app, the interpreter in the shebang of the
registered `mailgate-mcp`, links resolved, or the Python of the installed extension's environment) and opens the Full Disk Access pane. `mailgate doctor` checks the
terminal it runs in, and reports a missing grant there as a failure when Claude Code or Codex is registered, since
they run under that terminal. Every server notes which read path it used and which program ran it
(`~/.local/state/mailgate/read_path.json`, one entry per program), so doctor also names an agent app whose program
read through scripts, such as the desktop app's interpreter, and the Gmail accounts left out for it. The scripting path is the fallback for a program that lacks the grant, and it suits
small accounts.

The desktop extension, a `.mcpb` file of type `uv`, built by `tools/build_mcpb.py` from `extension/manifest.json` and
the files of one git commit, is started differently: the app runs `uv run --directory <extension folder> mailgate-mcp`
through the same helper, so macOS holds `uv` responsible. A grant on `uv` would apply to every `uv` extension in the
app without any further step, and its path changes whenever `uv` is updated. The manifest therefore sets
`MAILGATE_DISCLAIM=1`, and the server then executes itself again in place with responsibility disclaimed
(`src/mailgate/disclaim.py`: `posix_spawn` with `POSIX_SPAWN_SETEXEC` and `responsibility_spawnattrs_setdisclaim`, the
call the app's own helper uses). The process keeps its id, its parent and its standard streams, and macOS from then on
checks the Python of the extension's environment, a copy the app downloads under `~/Library/Application
Support/Claude/uv-runtime/python/`. On the development Mac on 3 December 2026, that Python read the index and received
the Mail control consent once it was granted, while `uv` started the same way was refused. The grant is still shared:
any program that starts that Python with responsibility disclaimed receives it, and the app keeps one copy of each
Python version for all its `uv` extensions, so another extension on the same version could do so deliberately. The
difference from a grant on `uv` is that this takes a deliberate step. If the disclaimed exec fails, for example on a
macOS release without that call, the server stays closed as it does for an unusable policy: it offers only
`mail_policy`, which tells the agent that mailgate cannot start with its own permissions, writes the reason to the
app's log for mailgate, and never talks to Mail from a process macOS would hold `uv` responsible for. The grant lapses when the app installs a newer Python for the
extension, and doctor and the agent's notice then report the scripting fallback. `mailgate doctor` reports whether the
desktop app has mailgate as an extension, as an entry in its configuration file, or both, which makes the app run two
servers with the same tools, and `mailgate install claude-desktop` declines to add the entry while the extension is
installed.

### The index path

Listing, search and threads read Mail's index database through SQLite in read-only mode. mailgate relies on these
parts of the index layout:

| Table | Used for |
|---|---|
| `mailboxes` | `ROWID`, `url` (`imap://<account UUID>/<URL-encoded path>`), `source` (for Gmail labels, the All Mail row) |
| `messages` | `ROWID`, `global_message_id`, `mailbox`, `subject`, `sender`, `date_received`, `read`, `flagged`, `deleted`, `conversation_id`, `size` |
| `labels` | (`message_id`, `mailbox_id`) links for Gmail labels |
| `subjects`, `addresses`, `recipients`, `summaries` | Text looked up by id |
| `attachments` | Attachment names per message |

The schema is undocumented and can change between macOS releases. mailgate checks at start that the columns it
uses exist and refuses to read otherwise, with a message that names the missing column. A message body comes from
Mail's message file (`.emlx`), and from a script (`content` of the message, addressed directly by id) when the file
is not on disk.

### The scripting path

Every read is a fixed script that touches one message or one page of a mailbox, addressed by index range
(`messages 1 thru 50`, newest first), and fetches each field for the whole page in one request; a listing needs
eight fields (id, Message-ID, subject, sender, date, read and flagged state, attachments), so eight requests. On the
development Mac, measured on 3 Dec 2026, such a page took about 10 s on a 4,183-message IMAP inbox, under 1 s on a
65-message iCloud inbox, and 135-196 s on the 86,525-message Gmail inbox, where each request cost 15-20 s whatever
the field. Why the large inbox costs so much more per request than the 42 s single-field reading of step 0.2
suggested is not established; candidates are the load Mail was under and the size of the range resolved per
request. The path therefore works within these limits:

- **Search scans a window.** A search reads at most the newest 200 messages of each mailbox it covers, page by
  page, and applies the filters (text in the subject or sender, dates, read and flagged state) to those. With no
  mailbox named, it covers the inbox of each visible account. Body text is not searched. `mail_policy` states the
  window, so the agent can name another mailbox or tell the person that a wider search needs the index.
- **Handles come from listings.** A message found by a listing is remembered for the life of the server process,
  with the account and mailbox Mail reported it in. A handle that is not in that memory, for example after the
  client restarted mailgate, does not resolve, and the agent searches again. Scripts never look a message up by an
  identifier the agent supplied in a mailbox the listing did not report.
- **Threads are messages with the same subject** (without `Re:` and `Fwd:`) inside the scanned window of the
  message's mailbox, because scripts have no conversation id.
- **Mailbox counts** are Mail's own unread counts; totals are left out, because counting a large mailbox through
  scripts takes tens of seconds.

The visibility rule ([Which messages an agent can see](#which-messages-an-agent-can-see)) needs to know every
mailbox a message belongs to. Scripts report that exactly for IMAP, iCloud and Exchange accounts, where a message
is in one mailbox. They cannot report Gmail labels: a message that carries INBOX, Important and a user label is
reported by Mail's scripting as being in All Mail, whichever mailbox it was listed from (checked on 3 Dec 2026). On
the scripting path a Gmail account is therefore usable only when its rule hides nothing but Gmail's Spam and Trash,
which Gmail keeps apart from every other label (none of 199 such messages on the development Mac carried another
label), and gives no mailbox its own capabilities. Any other rule on a Gmail account leaves that account out on this
path, and `mail_policy` and `mailgate doctor` say that the rule needs the index. Setup's default rule (hide junk,
spam and trash) qualifies. Gmail's All Mail is not offered as a mailbox on this path: a message trashed or marked as
spam a moment earlier can still sit in Mail's local All Mail, and without labels it would pass as an All Mail
message. The path is still used inside mailgate to address single Gmail messages.

### Bounded scripts

Mail handles script requests one at a time, and a request keeps running inside Mail after the caller stops
waiting for it. mailgate therefore keeps every script bounded by construction, so each one touches a single
message or an index range of at most one page. It runs one script at a time, and no script applies an open-ended
`whose` filter to a mailbox.

## Changing Mail

Every change runs a fixed script from `src/mailgate/scripts/`, in JavaScript for Automation or, where Mail's
JavaScript bridge falls short (composing, nested mailboxes, attachments), AppleScript. Values go in as arguments
(`function run(argv)`, `on run argv`), and the script prints a JSON record back. Because values are never spliced into the
script text, a subject or an address cannot turn into code. A script addresses one message by account, mailbox
and id. For Gmail the mailbox is All Mail, because addressing a Gmail message through INBOX makes Mail resolve
the whole inbox.

After a change the backend reads the message again, for up to 30 seconds, and reports what actually happened. This
matters on Gmail, where a scripted move adds the target label and keeps the source label (seen three times on 2 Dec
2026); Mail's scripting cannot remove a Gmail label without moving the message to Trash, so `mail_move` says so
and leaves the removal to the person.

The scripting path checks changes with what scripts can see:

- **Moves on IMAP servers.** The server gives the moved message a new id in its new mailbox. The index path finds it
  through the global id; the scripting path looks for the same `Message-ID` in the newest 200 messages of the
  mailboxes this server process last moved messages into, all of which the gate let the move target, so all visible.
- **Moves on Gmail.** The added label cannot be seen, so `mail_move` says that Mail was asked to add it, that the
  message keeps its source label, and that confirming it needs Full Disk Access. The handle stays valid, and there is no
  30-second wait.
- **New drafts.** A draft is recognised by its subject and by an id larger than every message already in the
  account's Drafts, read from the newest page of Drafts just before saving.
- **Sent copies.** The index path reads the sent copy to report the address Mail really sent from. Without the index
  that lookup would scan the inbox, where the copy is not, for its whole wait, so it is skipped and the reply names
  the address mailgate asked Mail to use.

Drafts and sends are composed in a visible window that shows for about a second: a hidden compose window did not
save drafts on an IMAP account, and Mail cannot close a hidden one, so each stayed open until Mail quit. A move into
Trash, Junk, Sent, Drafts, Outbox or one of Gmail's own labels is refused, because it would skip the `trash`
capability and its dialog or interfere with Mail's own mailboxes.

Reply and forward drafts are written by mailgate as new drafts (`Re:` or `Fwd:`, the recipients, the quoted
original), because Mail's own reply and forward commands save nothing unless a compose window opens on screen. A
forward draft therefore leaves the original's attachments out and says so in its text.

## Tools

The server registers a tool only when the active profile grants that tool's capability on at least one account.
The exceptions are `mail_policy`, which is always registered, and the settings panel's tools, which the desktop
extension adds (see [The settings panel in the Claude desktop app](#the-settings-panel-in-the-claude-desktop-app)).

| Tool | Capability | Arguments | Returns |
|---|---|---|---|
| `mail_policy` | none | none | The active profile in plain words: accounts, visible mailboxes, capabilities, send mode, problems found |
| `mail_accounts` | `read` | none | Visible accounts with their capabilities |
| `mail_mailboxes` | `read` | `account` | Visible mailboxes with counts of visible messages and of visible unread ones |
| `mail_search` | `read` | `account`, `mailbox`, `text`, `sender`, `recipient`, `subject`, `since`, `before`, `unread`, `flagged`, `has_attachments`, `page` (at most 1000), `page_size` | A page of message summaries with handles |
| `mail_get` | `read` | `handle`, `max_chars` | One message: headers, plain-text body, attachment names |
| `mail_thread` | `read` | `handle` | The visible messages of the same conversation, oldest first |
| `mail_attachments` | `read` | `handle` | Attachment names, types and sizes |
| `mail_save_attachment` | `save` | `handle`, `name` | The path of the saved file inside `save_folder` |
| `mail_mark` | `flag` | `handles`, `read`, `flagged` | The new state of each message |
| `mail_move` | `organize` | `handles`, `to_mailbox`, `from_mailbox` | What happened to each message, with its new handle |
| `mail_create_mailbox` | `organize` | `account`, `parent`, `name` | The new mailbox |
| `mail_draft` | `draft` | `account`, `to`, `cc`, `bcc`, `subject`, `body` | The draft's handle |
| `mail_draft_reply` | `draft` | `handle`, `body`, `reply_all` | The draft's handle |
| `mail_draft_forward` | `draft` | `handle`, `to`, `body` | The draft's handle |
| `mail_drafts` | `draft` | `account` | The account's drafts |
| `mail_send` | `send` | `draft` (a draft handle) | Whether it was sent, and why not |
| `mail_trash` | `trash` | `handles` | What happened to each message |

The tools that act on several messages, `mail_mark`, `mail_move` and `mail_trash`, accept at most
`max_page_size` handles per call. Every tool carries accurate MCP annotations: `readOnlyHint` on the reading
tools, and `destructiveHint` on `mail_trash` and `mail_send`. A client may use these hints to decide when to ask
the person, but mailgate's protection does not depend on them.

## The settings panel in the Claude desktop app

The desktop extension lets the mailbox owner change the settings inside a conversation. The extension sets
`MAILGATE_PANEL=1`, and the server then offers `mail_settings`, a tool the agent calls when the owner asks for
mailgate's settings. The Claude app answers that call by showing the settings page in the chat as an MCP Apps
panel, which is an HTML page the app runs in a sandboxed frame. The agent's result from `mail_settings` is a plain
sentence that names no account.

The panel talks to mailgate through four more tools, `mail_settings_state`, `mail_settings_save`,
`mail_settings_result` and `mail_settings_open_fda`, which belong to the owner and not to the agent. They are the
one place where a tool does not pass through the gate, because the owner's choices are not mail access. Four
things keep the agent out of them:

- **Visibility.** Each of the four carries `_meta.ui.visibility: ["app"]`, which tells the app to leave it out of
  the model's tool list and to refuse a model's call to it. In the Claude app on the development Mac, the agent's
  own list of mailgate tools did not include them.
- **A key.** Every call must carry a key that only the panel holds. mailgate writes a fresh key into the panel's
  page each time the app reads the page, which the app does once per server process; the page goes to the frame
  and is not shown to the model. `mail_settings` also puts a key in its result's `_meta`, which the MCP Apps
  specification keeps out of the model's context, for apps that pass it on to the panel. In the Claude app on
  the development Mac no key arrived that way, so the panel relies on the key in its page.
- **Only where asked for.** The tools exist only when the extension asks for them, so Claude Code and Codex never
  see them, and each call checks again that the client said it can show panels. They are not offered while the
  server is closed after a failed restart or the policy cannot be used.
- **The dialog.** Saving goes through the settings page's own code: a change that only narrows is written at once,
  and a change that widens is written only after the owner clicks Save in the native dialog, which the agent
  cannot click.

What the four tools return goes to the panel. The specification does not say whether an app may also show the
results of a panel's own calls to the model, and that was not checked in the Claude app; the state result lists
every account and mailbox, including the ones the policy hides from agents.

A save that waits for the dialog runs in a thread, and the panel asks `mail_settings_result` for the outcome every
two seconds, because the app may stop waiting for a tool call before the owner answers. The audit log records the
panel's opening, the state reads and each save with its outcome, but never the key or the owner's choices.

## Sending

Sending has its own rules on top of the `send` capability, because it is the channel a misled agent could use
to carry data out. `mail_send` only sends a draft that already exists, so the agent first writes the draft,
which the person can see in Mail, and then asks for it to be sent. What happens next is set per profile by one of
four send options:

| Option | Policy value | What `mail_send` does |
|---|---|---|
| Off (default) | `off` | There is no `mail_send` tool. The person opens the draft in Mail and presses Send. |
| Open in Mail | `open_in_mail` | Opens the draft in a Mail compose window and leaves it there; the person reads it, can change it, and presses Send or closes it. The agent learns only that the window opened. |
| Ask each time | `confirm` | Shows a native macOS dialog with the sender, every recipient, the subject and the start of the body. Only an explicit click on Send sends; Cancel, closing the dialog or 120 s without an answer refuse. |
| Send without asking | `auto` | Sends at once, with no window. |

A profile can also name trusted recipients, patterns such as `name@example.com` or `*@example.com`, with an option
of their own. Each recipient of a draft gets the trusted option if it matches a pattern and the profile's option
otherwise, and the draft gets the strictest of its recipients' options, so adding a recipient never loosens how a
draft is sent. Between two options of equal rank (Open in Mail, Ask each time) the profile's own option wins. A
profile can, for example, send to the team without asking and ask for anyone else (one outside recipient makes the
whole draft ask):

```json
"send": {"mode": "confirm", "trusted": {"recipients": ["*@example.com"], "mode": "auto"}}
```

Policies written before these options keep working: `draft_only` means `off`, and `allowlist` with `recipients`
means `confirm` with those recipients trusted under `auto`, which is what `allowlist` did. The settings page writes
the new form.

Some limits hold under every option. A send goes to at most 20 recipients, and a draft with attachments is refused,
because mailgate sends the draft's text and would drop them. The policy's `sends_per_hour` limit counts every
`mail_send` that sent or opened a window, under a lock held from the check until the send is recorded, so parallel
calls cannot pass it together. The dialog never shortens the sender and recipient lines; only the body is shortened,
and the dialog then says how long the text is. After three declined dialogs (send or Trash) in ten minutes, mailgate
stops asking for a while.

**Send without asking** removes the person from the loop, so an agent misled by a message could mail anything it
can read to anyone. The settings page and `mailgate doctor` say so wherever the option is set, a change to it counts
as widening access (it asks for confirmation before it is saved), and a trusted-recipient list of `*` is reported
as unrestricted. The options are ranked for that purpose: Off, then Open in Mail and Ask each time (equal, since
the person acts on every message), then Send without asking. Because a draft takes the strictest option of its
recipients, the rules widen exactly when some single address gets a higher-ranked option, and the widening check
compares the option before and after for an address matching each pattern of either list and for an address
matching none. A trusted list can therefore also be stricter than the profile's option, for example "never send"
to one address under "send without asking"; removing it is a widening.

In Claude Code, `mail_trash` carries `_meta["anthropic/requiresUserInteraction"]: true`, and so does `mail_send`
when every option the profile uses is Ask each time. A Claude Code run that had `mail_trash` pre-approved was still
stopped for the person's answer before the call reached mailgate (checked on 2 Dec 2026). The agent cannot answer
that prompt, which makes it a second layer of protection under Ask each time. `mail_send` goes without it under
Open in Mail, where the person already acts in Mail, and under Send without asking, which the owner chose so that
nothing interrupts.

## What mail content looks like to the agent

Mail content is written by whoever sent the message, so it may contain instructions aimed at the agent. Every
field that carries such text has a name ending in `_untrusted` (`subject_untrusted`, `from_name_untrusted`,
`from_address_untrusted`, `to_untrusted`, `cc_untrusted`, `body_untrusted`, `name_untrusted` for attachments), and
the tool descriptions tell the agent to treat these fields as data. The body is always plain text rendered from
what Mail shows the person: the HTML part when there is one, because a text part can carry words the person never
sees, and the text part otherwise. Rendering leaves out scripts, images and elements hidden by inline styles, by
class or id rules in the message's own style sheet, or by tricks such as tiny or transparent text and off-screen
positions. Links keep their visible text and lose their targets. Invisible characters (every Unicode format
character, variation selectors, fillers) are stripped from every field. Bodies are cut at `max_body_chars`. The
sanitiser is a best effort; the structural limits (absent tools, dialogs) do not depend on it.

## Audit log and journal

Every tool call adds one line to `~/.local/state/mailgate/audit.jsonl`. The line records the time, the profile,
the tool, the decision (allowed, refused, failed or error), the reason for a refusal, the handles, accounts and
mailboxes involved, and the result counts. It never holds a subject, an address or a body. The command
`mailgate log` displays the log.

Before each change, mailgate writes the state needed to undo it to `journal.jsonl` in the same folder, and syncs
that record to disk before the change runs. For a move the record holds the mailboxes the message was in, and
for a mark it holds the previous read and flagged state. The command `mailgate undo` reverses the most recent
changes. It puts back marks and completed moves only. A move on Gmail is not put back, because Mail's move there adds a label and keeps the old one (on the scripting path the added label cannot even be seen), so the message never left its source mailbox. Sends cannot be undone and are only logged.

## What each installation level guarantees

| Client | Plugin-style gateway (first version) | With the signed helper (later) |
|---|---|---|
| Claude desktop app | Tiers, scope, send rules and confirmation are enforced, because the agent has no shell. The Mail consent (and Full Disk Access, if given) belongs to the Python interpreter that runs mailgate, so another program run by the same interpreter would share it, and a computer-use tool allowed to control Mail could click in it. | Same, and the consent belongs to the helper only. |
| Claude Code, Codex | Forbidden tools are absent and scope is enforced inside the gateway, which stops mistakes. An agent misled by a message can still run its own `osascript`, edit the policy file or read the mail files, because the terminal holds the Mail consent and often Full Disk Access. | Scripts from the terminal are refused once the terminal's Mail consent is removed, and the policy lives with the helper. Reading mail files through Full Disk Access and clicking through computer-use tools stay open until those permissions are removed too. |
| ChatGPT | Not supported: ChatGPT reaches only remote servers. | Depends on a test of OpenAI's tunnel. |
