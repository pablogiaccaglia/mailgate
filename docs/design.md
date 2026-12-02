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
message `id`, and `gid` is the index's global message id, which every copy of the same RFC message shares.

The gate resolves a handle again every time it is used. It reads the row, checks that the row's `gid` matches,
recomputes the message's mailboxes and checks the scope again. A handle the agent invented or edited either
resolves to nothing or resolves to a message that goes through the same scope check as any other, so forging a
handle gives the agent no extra access. A handle is never followed to another row with the same `gid`: whether
such a follow succeeded would tell an agent which rows exist in hidden accounts. A move that gives a message a new
row returns its new handle instead.

## Reading Mail

Listing, search and threads read Mail's index database through SQLite in read-only mode. The index is the main
read path because it is much faster than scripts: on the development Mac, a page of 50 messages from an
86,525-message inbox takes 0.05 s from the index and 42 s through scripts. mailgate relies on these parts of
the index layout:

| Table | Used for |
|---|---|
| `mailboxes` | `ROWID`, `url` (`imap://<account UUID>/<URL-encoded path>`), `source` (for Gmail labels, the All Mail row) |
| `messages` | `ROWID`, `global_message_id`, `mailbox`, `subject`, `sender`, `date_received`, `read`, `flagged`, `deleted`, `conversation_id`, `size` |
| `labels` | (`message_id`, `mailbox_id`) links for Gmail labels |
| `subjects`, `addresses`, `recipients`, `summaries` | Text looked up by id |
| `attachments` | Attachment names per message |

The schema is undocumented and can change between macOS releases. mailgate checks at start that the columns it
uses exist and refuses to read otherwise, with a message that names the missing column.

Reading the index needs Full Disk Access for the app that runs mailgate: the terminal for Claude Code and Codex,
the Claude app for the Claude desktop app. Setup asks for it, and `mailgate doctor` checks it. mailgate has no
slower read path for clients without it, because listing a large mailbox through scripts takes tens of seconds
(42 s for 50 messages of an 86,525-message inbox). Full Disk Access is a broad permission: every other extension
running inside the same app can read any file too, which the README states where it asks for it.

A message body comes from Mail's message file (`.emlx`), and from a script (`content` of the message, addressed
directly by id) when the file is not on disk.

Mail handles script requests one at a time, and a request keeps running inside Mail after the caller stops
waiting for it. mailgate therefore keeps every script bounded by construction, so each one touches a single
message or an index range of at most one page. It runs one script at a time, and no script applies an
open-ended `whose` filter to a mailbox.

## Changing Mail

Every change runs a fixed script from `src/mailgate/scripts/`, in JavaScript for Automation or, where Mail's
JavaScript bridge falls short (composing, nested mailboxes, attachments), AppleScript. Values go in as arguments
(`function run(argv)`, `on run argv`), and the script prints a JSON record back. Because values are never spliced into the
script text, a subject or an address cannot turn into code. A script addresses one message by account, mailbox
and id. For Gmail the mailbox is All Mail, because addressing a Gmail message through INBOX makes Mail resolve
the whole inbox.

After a change the backend reads the index again, for up to 30 seconds, and reports what actually happened. This
matters on Gmail, where a scripted move adds the target label and keeps the source label (seen three times on 2 Dec
2026); Mail's scripting cannot remove a Gmail label without moving the message to Trash, so `mail_move` says so
and leaves the removal to the person.

Drafts and sends are composed in a visible window that shows for about a second: a hidden compose window did not
save drafts on an IMAP account, and Mail cannot close a hidden one, so each stayed open until Mail quit. A move into
Trash, Junk, Sent, Drafts, Outbox or one of Gmail's own labels is refused, because it would skip the `trash`
capability and its dialog or interfere with Mail's own mailboxes.

Reply and forward drafts are written by mailgate as new drafts (`Re:` or `Fwd:`, the recipients, the quoted
original), because Mail's own reply and forward commands save nothing unless a compose window opens on screen. A
forward draft therefore leaves the original's attachments out and says so in its text.

## Tools

The server registers a tool only when the active profile grants that tool's capability on at least one account.
The one exception is `mail_policy`, which is always registered.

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

## Sending

Sending has its own rules on top of the `send` capability, because it is the channel a misled agent could use
to carry data out. `mail_send` only sends a draft that already exists, so the agent first writes the draft,
which the person can see in Mail, and then asks for it to be sent. The send mode in the policy decides what
happens next:

| Mode | Behaviour |
|---|---|
| `draft_only` (default) | No `mail_send` tool. The person opens the draft in Mail and presses Send. |
| `confirm` | Every send shows a native macOS dialog with the sender, every recipient, the subject and the start of the body. Only an explicit click on Send sends; Cancel, closing the dialog or 120 s without an answer refuse. |
| `allowlist` | A draft whose recipients all match the policy's `recipients` patterns (`name@example.com`, `*@example.com`) is sent without a dialog; any other draft gets the dialog. |

A send goes to at most 20 recipients, and a draft with attachments is refused, because mailgate sends the draft's
text and would drop them. The dialog never shortens the sender and recipient lines; only the body is shortened, and
the dialog then says how long the text is. The policy's `sends_per_hour` limit caps the number of sends in every
mode, counted under a lock held from the check until the send is recorded, so parallel calls cannot pass it
together. After three declined dialogs (send or Trash) in ten minutes, mailgate stops asking for a while.

In Claude Code, `mail_send` and `mail_trash` also carry `_meta["anthropic/requiresUserInteraction"]: true`. A
Claude Code run that had `mail_trash` pre-approved was still refused ("requires permission") before the call
reached mailgate (checked on 2 Dec 2026). The agent cannot answer that prompt, which makes it a second layer of
protection; it comes from the client, and the dialog is the layer mailgate controls.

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
changes. Sends cannot be undone and are only logged.

## What each installation level guarantees

| Client | Plugin-style gateway (first version) | With the signed helper (later) |
|---|---|---|
| Claude desktop app | Tiers, scope, send rules and confirmation are enforced, because the agent has no shell. The Mail consent belongs to the Claude app, so another installed extension that runs scripts would share it, and a computer-use tool allowed to control Mail could click in it. | Same, and the consent belongs to the helper only. |
| Claude Code, Codex | Forbidden tools are absent and scope is enforced inside the gateway, which stops mistakes. An agent misled by a message can still run its own `osascript`, edit the policy file or read the mail files, because the terminal holds the Mail consent and often Full Disk Access. | Scripts from the terminal are refused once the terminal's Mail consent is removed, and the policy lives with the helper. Reading mail files through Full Disk Access and clicking through computer-use tools stay open until those permissions are removed too. |
| ChatGPT | Not supported: ChatGPT reaches only remote servers. | Depends on a test of OpenAI's tunnel. |
