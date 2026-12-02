# mailgate design

mailgate is an MCP server that sits between an AI agent and Apple Mail on a Mac. The mailbox owner writes a
policy saying which actions the agent may take and on which accounts and mailboxes, and mailgate offers the
agent only those actions, on only those messages. This document describes how mailgate does that: the parts
of the server, the policy file, how messages are found and addressed, the tools, and what each level of
installation does and does not guarantee. The measurements that shaped the read path are in
`program/STATUS.md`, section "Findings to carry forward".

## Contents

- [Parts](#parts)
- [Policy](#policy)
- [Which messages an agent can see](#which-messages-an-agent-can-see)
- [Message handles](#message-handles)
- [Reading Mail](#reading-mail)
- [Changing Mail](#changing-mail)
- [Tools](#tools)
- [Sending](#sending)
- [What mail content looks like to the agent](#what-mail-content-looks-like-to-the-agent)
- [Audit log and journal](#audit-log-and-journal)
- [What each installation level guarantees](#what-each-installation-level-guarantees)

## Parts

Every request from the agent goes through the same path. The MCP server receives a tool call, the gate checks
it against the policy, the backend reads or changes Mail, and the gate filters the result before it goes back.
No tool reaches the backend without passing the gate.

| Part | Input | Output | Job |
|---|---|---|---|
| `policy` | the policy file | a validated `Policy` object, or an error | Parse, validate (unknown keys and values are errors), and answer "may profile P do capability C on mailbox M of account A". Pure functions, no I/O apart from reading the file. |
| `gate` | a tool call and the active profile | a decision, the resolved targets, the filtered result | Authorise, resolve handles to messages, re-check the scope of every message, drop results outside the scope, write the audit line. |
| `index` | queries from the gate | rows | Read Mail's index database (`Envelope Index`) read-only. |
| `scripts` | an operation name and arguments | a JSON record | Run one fixed JavaScript for Automation file against Mail with the values as arguments. |
| `backend` | operations such as `list`, `search`, `get`, `move` | records | Combine `index`, message files and `scripts`; a fake backend replaces all three in tests. |
| `sanitize` | a raw message | plain text fields | Choose the text part, render HTML to text, drop remote images, hidden text and scripts, cap the length. |
| `confirm` | a summary of the action | yes or no | Show a native macOS dialog; a timeout counts as no. |
| `audit`, `journal` | decisions and changes | lines in two files | Log every call; record the state before every change so it can be undone. |
| `server` | the policy and the profile name | the MCP tool list | Register only the tools the profile can use and wrap each one so expected errors become readable refusals. |

## Policy

The policy lives at `~/.config/mailgate/policy.json` (mode 600). It is JSON because the people who edit it by
hand are the same people who edit other agent tools' configuration, and because the settings screen and the
command line write it without extra dependencies. mailgate re-reads the file when it changes.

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
      "send": {"mode": "draft_only"}
    },
    "reader": {
      "accounts": {"Work": {"capabilities": ["read"], "mailboxes": {"mode": "only", "names": ["INBOX"]}}},
      "send": {"mode": "draft_only"}
    }
  },
  "save_folder": "~/Downloads/mailgate",
  "limits": {"page_size": 25, "max_page_size": 100, "max_body_chars": 20000, "sends_per_hour": 10}
}
```

The file has two layers. The top-level `accounts` block is the ceiling: it names every account an agent may
ever see, pins each one to the identifier Mail gives it (`uuid`), and lists the most any profile may do there
(`max`). The `profiles` block holds named profiles; a client chooses one with `--profile`, and `default_profile`
applies otherwise. A profile can only narrow the ceiling, so a profile that names a capability outside `max` is
an error, not a silent cut.

Account names are what people see in Mail, so the file uses them. The `uuid` is what Mail uses internally and
does not change when an account is renamed. When an account named in the policy is missing from Mail, or its
identifier differs from `uuid`, the account is treated as unknown.

Inside a profile, `mailboxes` says which mailboxes of the account are visible: `all_except` a list, or `only` a
list. Names are mailbox paths as Mail shows them, with `/` between levels (`Clients/ACME`), and a name covers
the mailboxes below it. Some IMAP servers (Aruba among them) keep every folder inside the inbox, and Mail's index
records that prefix (`INBOX/Trash`) while Mail shows `Trash`; mailgate uses Mail's names, so the policy says `Trash`. `INBOX` names the inbox whatever its letter case, and covers only the inbox: some IMAP
servers keep every folder under it (`INBOX/Sent`, `INBOX/Trash`), so a child of the inbox is listed by its full
path. `overrides` gives a mailbox its own capability set, which replaces the
account's set for messages in that mailbox and must stay within `max`.

**Failing closed.** If the file is missing, unreadable, has an unknown key, an unknown capability, a profile
that exceeds `max`, or an unknown `version`, the server registers only `mail_policy`, which reports the
problem in plain words. If the policy names an account that Mail does not have, that account is ignored and
`mail_policy` and `mailgate doctor` report it; the rest of the policy works.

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

Every capability other than `read` needs `read` on the same message, because an agent cannot act on what it
cannot see. Permanent deletion, emptying the Trash, Mail rules and export of whole mailboxes have no capability
and no tool.

**Presets.** The settings screen and `mailgate setup` offer four presets that fill in `capabilities`:

| Preset | Capabilities | Comparable to |
|---|---|---|
| Read only | `read` | Gmail `gmail.readonly`, Microsoft `Mail.Read` |
| Read and draft | `read`, `draft` | Microsoft `Mail.ReadWrite` without organising |
| Assistant | `read`, `flag`, `organize`, `draft`, `save` | Microsoft `Mail.ReadWrite` |
| Full | all seven, with `send` in mode `confirm` | Gmail `gmail.modify` with confirmed sending |

## Which messages an agent can see

A message is visible to a profile when its account is listed in the profile and every mailbox the message
belongs to is visible. The capabilities the profile has on the message are the intersection of the capability
sets of those mailboxes. Requiring every mailbox, rather than any, means that hiding a mailbox hides its
messages even when they also sit somewhere visible.

What "the mailboxes a message belongs to" means depends on the account:

- **IMAP, iCloud and Exchange accounts.** A message is in exactly one mailbox.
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

A search without an account argument covers the visible scope of every listed account, never the whole store.

## Message handles

Tools never take a subject or a sender to pick a message. Search, listing and thread tools return a handle for
each message, and every other tool takes handles. A handle is a short string, `m1-<row>-<gid>`, where `row` is
the message's row id in Mail's index (the same number scripts see as the message `id`) and `gid` is the index's
global message id, which every copy of the same RFC message shares.

The gate re-resolves a handle on every use: it reads the row, checks that its `gid` matches, recomputes the
message's mailboxes and checks the scope again. A handle the agent made up or edited either does not resolve or
resolves to a message the scope check judges like any other, so forging gains nothing. When a row no longer
exists, the gate looks for a row with the same `gid` in the same account and uses it if exactly one is visible;
this covers a move that gave the message a new row. A row that exists but is hidden is never followed to a
visible copy, even though the same message can sit in two accounts with the same `gid`.

## Reading Mail

Listing, search and threads read the index database with SQLite in read-only mode. On the development Mac a
page of 50 messages of an 86,525-message inbox takes 0.05 s from the index and 42 s through scripts, which is why
the index is the main read path. The index layout mailgate relies on:

| Table | Used for |
|---|---|
| `mailboxes` | `ROWID`, `url` (`imap://<account UUID>/<URL-encoded path>`), `source` (for Gmail labels, the All Mail row) |
| `messages` | `ROWID`, `global_message_id`, `mailbox`, `subject`, `sender`, `date_received`, `read`, `flagged`, `deleted`, `conversation_id`, `size` |
| `labels` | (`message_id`, `mailbox_id`) links for Gmail labels |
| `subjects`, `addresses`, `recipients`, `summaries` | Text looked up by id |
| `attachments` | Attachment names per message |

The schema is undocumented and can change with macOS releases. mailgate checks at start that the columns it
uses exist and refuses to read otherwise, with a message that names the missing column.

Reading the index needs Full Disk Access for the app that runs mailgate: the terminal for Claude Code and Codex,
the Claude app for the Claude desktop app. Setup asks for it, and `mailgate doctor` checks it. mailgate has no
slower read path for clients without it, because listing a large mailbox through scripts takes tens of seconds
(42 s for 50 messages of an 86,525-message inbox). Full Disk Access is a broad permission: every other extension
running inside the same app can read any file too, which the README states where it asks for it.

A message body comes from Mail's message file (`.emlx`), and from a script (`content` of the message, addressed
directly by id) when the file is not on disk.

Mail answers script requests one at a time, and a request keeps running inside Mail after the caller gives up.
Every script mailgate runs is therefore bounded by construction (one message, or an index range of at most one
page), mailgate runs one script at a time, and no script uses an open-ended `whose` filter on a mailbox.

## Changing Mail

Every change runs a fixed JavaScript for Automation file from `src/mailgate/scripts/`, with values passed as
arguments (`function run(argv)`) and a JSON record printed back. Values are never spliced into script text, so a
subject or an address cannot become code. A script addresses one message by account, mailbox and id; for Gmail
the mailbox is All Mail, because addressing a Gmail message through INBOX makes Mail resolve the whole inbox.

After a change the backend reads the index again, for up to 30 seconds, and reports what actually happened. This
matters on Gmail, where a scripted move adds the target label and keeps the source label (seen three times on 2 Dec
2026); Mail's scripting cannot remove a Gmail label without moving the message to Trash, so `mail_move` says so
and leaves the removal to the person.

Reply and forward drafts are written by mailgate as new drafts (`Re:` or `Fwd:`, the recipients, the quoted
original), because Mail's own reply and forward commands save nothing unless a compose window opens on screen. A
forward draft therefore leaves the original's attachments out and says so in its text.

## Tools

The server registers a tool only when the active profile grants its capability on at least one account.
`mail_policy` is always registered.

| Tool | Capability | Arguments | Returns |
|---|---|---|---|
| `mail_policy` | none | none | The active profile in plain words: accounts, visible mailboxes, capabilities, send mode, problems found |
| `mail_accounts` | `read` | none | Visible accounts with their capabilities |
| `mail_mailboxes` | `read` | `account` | Visible mailboxes with total and unread counts |
| `mail_search` | `read` | `account`, `mailbox`, `text`, `from`, `to`, `subject`, `since`, `before`, `unread`, `flagged`, `has_attachments`, `page`, `page_size` | A page of message summaries with handles |
| `mail_get` | `read` | `handle`, `max_chars` | One message: headers, plain-text body, attachment names |
| `mail_thread` | `read` | `handle` | The visible messages of the same conversation, oldest first |
| `mail_attachments` | `read` | `handle` | Attachment names, types and sizes |
| `mail_save_attachment` | `save` | `handle`, `name` | The path of the saved file inside `save_folder` |
| `mail_mark` | `flag` | `handles`, `read`, `flagged` | The new state of each message |
| `mail_move` | `organize` | `handles`, `to_mailbox` | What happened to each message |
| `mail_create_mailbox` | `organize` | `account`, `parent`, `name` | The new mailbox |
| `mail_draft` | `draft` | `account`, `to`, `cc`, `bcc`, `subject`, `body` | The draft's handle |
| `mail_draft_reply` | `draft` | `handle`, `body`, `reply_all` | The draft's handle |
| `mail_draft_forward` | `draft` | `handle`, `to`, `body` | The draft's handle |
| `mail_drafts` | `draft` | `account` | The account's drafts |
| `mail_send` | `send` | `draft` (a draft handle) | Whether it was sent, and why not |
| `mail_trash` | `trash` | `handles` | What happened to each message |

`mail_mark`, `mail_move` and `mail_trash` take at most `max_page_size` handles per call. Tools carry accurate
MCP annotations (`readOnlyHint` on reading tools, `destructiveHint` on `mail_trash` and `mail_send`); clients
may use them to decide when to ask, but mailgate does not depend on them.

## Sending

Sending is the channel through which a misled agent could carry data out, so it has its own rules on top of the
`send` capability. `mail_send` sends a draft that already exists, which means the agent first writes the draft
(visible in Mail) and then asks for it to go out.

| Mode | Behaviour |
|---|---|
| `draft_only` (default) | No `mail_send` tool. The person opens the draft in Mail and presses Send. |
| `confirm` | Every send shows a native macOS dialog with the sender, every recipient, the subject and the start of the body. Only an explicit click on Send sends; Cancel, closing the dialog or 120 s without an answer refuse. |
| `allowlist` | A draft whose recipients all match the policy's `recipients` patterns (`name@example.com`, `*@example.com`) is sent without a dialog; any other draft gets the dialog. |

`sends_per_hour` caps sends in every mode. In Claude Code, `mail_send` and `mail_trash` also carry
`_meta["anthropic/requiresUserInteraction"]: true`, so Claude Code asks the person before every call even in
auto mode. That prompt comes from the client and an agent cannot answer it, but it is a second layer: the
dialog is the one mailgate controls.

## What mail content looks like to the agent

Mail content was written by whoever sent the message, so it may contain instructions aimed at the agent. Every
field that carries such text has a name ending in `_untrusted` (`subject_untrusted`, `from_name_untrusted`,
`body_untrusted`, `attachment_name_untrusted`), and tool descriptions tell the agent that these fields are
data. The body is plain text: the text part when there is one, otherwise HTML rendered to text without remote
images, without elements hidden by style, and without scripts; links keep their visible text and drop their
targets unless the policy says otherwise. Bodies are cut at `max_body_chars`.

## Audit log and journal

Every tool call adds one line to `~/.local/state/mailgate/audit.jsonl`: time, profile, tool, decision
(allowed, refused, failed), the reason for a refusal, the handles, accounts and mailboxes involved, and result
counts. It never holds a subject, an address or a body. `mailgate log` shows it.

Before a change, `journal.jsonl` in the same folder receives the state needed to undo it (for a move, the
mailboxes the message was in; for a mark, the previous read and flagged state), written and synced to disk
before the change runs. `mailgate undo` reverses the most recent changes. Sends cannot be undone and are only
logged.

## What each installation level guarantees

| Client | Plugin-style gateway (first version) | With the signed helper (later) |
|---|---|---|
| Claude desktop app | Tiers, scope, send rules and confirmation are enforced, because the agent has no shell. The Mail consent belongs to the Claude app, so another installed extension that runs scripts would share it; `mailgate doctor` lists such extensions. | Same, and the consent belongs to the helper only. |
| Claude Code, Codex | Forbidden tools are absent and scope is enforced inside the gateway, which stops mistakes. An agent misled by a message can still run its own `osascript`, edit the policy file or read the mail files, because the terminal holds the Mail consent and often Full Disk Access. | Scripts from the terminal are refused once the terminal's Mail consent is removed, and the policy lives with the helper. Reading mail files through Full Disk Access and clicking through computer-use tools stay open until those permissions are removed too. |
| ChatGPT | Not supported: ChatGPT reaches only remote servers. | Depends on a test of OpenAI's tunnel. |
