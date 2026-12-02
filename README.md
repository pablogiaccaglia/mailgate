# mailgate

mailgate lets AI agents use Apple Mail on a Mac within limits that the mailbox owner sets. For each account, the
owner chooses what agents may do (read, mark, organise, write drafts, send, move to Trash) and which mailboxes they
can see. The agent sees nothing beyond those limits: a tool the policy does not allow is not offered, and messages
outside the visible accounts and mailboxes are never returned. The owner can also require a confirmation dialog
before an email is sent or moved to Trash, and only the owner can answer it, because the agent cannot click it.

mailgate is an MCP server, which means agent apps call its tools over MCP, the protocol they use for tools. It works
with Claude Code, Codex and the Claude desktop app. It reaches every account that Apple Mail holds, including IMAP
accounts such as Aruba that have no official connector of their own.

mailgate is in development: it is tested on one Mac (macOS 15.6) with Gmail and Aruba IMAP accounts.

## Contents

- [What mailgate protects against](#what-mailgate-protects-against)
- [Getting started without a terminal](#getting-started-without-a-terminal)
- [Getting started from a terminal](#getting-started-from-a-terminal)
- [The policy](#the-policy)
- [Tools](#tools)
- [How it works](#how-it-works)
- [Known limits](#known-limits)
- [Development](#development)

## What mailgate protects against

mailgate guards against two risks: an agent that makes a mistake, and an agent misled by the text of an email. The
second risk is called prompt injection, where a message contains instructions aimed at the agent. How firmly the
limits hold depends on whether the agent also has a shell on the same Mac.

| Agent app | What the policy guarantees |
|---|---|
| Claude desktop app | Every limit holds as long as the agent has neither a shell nor a tool that controls the screen: mailgate is then its only way to Mail. A computer-use tool can click in Mail directly, including on mailgate's own confirmation dialogs, so leave Mail out of what such a tool may control. The Claude app needs Full Disk Access to read Mail's index, and every other extension inside the Claude app shares that access. |
| Claude Code, Codex | Forbidden tools are absent and the scope is enforced inside mailgate, which stops mistakes. An agent determined to go around mailgate can still use its shell: run its own scripts against Mail, read the mail files, or edit the policy file, because the terminal holds the same macOS permissions. `mailgate doctor` says which apps hold them. |
| ChatGPT | Not supported: ChatGPT reaches only servers on the internet, not one on the Mac. |

Three more measures apply to every agent:

- **Mail text is marked as untrusted.** Every field that carries text written by a sender has a name ending in
  `_untrusted`, and the tool descriptions tell the agent to treat that text as data. Bodies come back as plain text,
  with scripts, remote images, link targets and text hidden by styling removed.
- **Sending and Trash ask the owner.** Depending on the policy, a native dialog shows the sender, every recipient
  and the start of the text before an email goes out, and lists the messages before they go to Trash. Only a click
  counts; Cancel or two minutes without an answer refuse. The two tools also carry the marker with which Claude Code
  asks the person before every call.
- **Everything is logged.** Every call adds a line to `~/.local/state/mailgate/audit.jsonl` with the tool, the
  decision, the reason and the message handles. The line never holds a subject, an address or a body, and
  `mailgate log` shows the recent lines.

## Getting started without a terminal

Someone comfortable with a terminal runs the installer once, as described in
[Getting started from a terminal](#getting-started-from-a-terminal). After that, everything is done in windows.

1. **Choose what agents may do.** For each Mail account, the installer asks you to pick one of five choices: not
   visible, read only, read and write drafts, assistant (read, mark, organise, draft and save attachments), or full
   (everything in assistant, plus sending and moving to Trash, each after your confirmation).
2. **Give the agent app Full Disk Access.** In System Settings, open Privacy & Security, then Full Disk Access, and
   turn on the Claude app (or your terminal). mailgate needs this because it reads Mail's own index of messages,
   which macOS protects.
3. **Allow Mail control once.** The first time an agent uses mailgate, macOS asks whether the app may control Mail.
   Click Allow.
4. **Change the choices later** by double-clicking **mailgate Settings** in the Applications folder of your home
   folder. A page opens in the browser showing each account with its mailboxes as checkboxes, the sending rules and
   the recent agent activity. A change that gives agents more access asks you to confirm it before it is saved.
   Restart the agent app afterwards so that it sees the new tools.

## Getting started from a terminal

mailgate runs on macOS with Apple Mail already set up, and it installs with [uv](https://docs.astral.sh/uv/).

```bash
# install, choose the policy, register in the agent apps found, and check
curl -LsSf https://raw.githubusercontent.com/pablogiaccaglia/mailgate/main/install.sh | bash

# or step by step
uv tool install git+https://github.com/pablogiaccaglia/mailgate
mailgate setup                              # asks, account by account; writes ~/.config/mailgate/policy.json
mailgate install claude-code                # or: codex, claude-desktop (each takes --profile and --dry-run)
mailgate doctor                             # checks Mail, permissions, the policy and the agent apps
```

Everyday commands:

| Command | What it does |
|---|---|
| `mailgate settings` | Opens the settings page |
| `mailgate policy show` | Prints the policy as a table |
| `mailgate log` | Shows the last agent calls and their decisions |
| `mailgate undo --last N` | Puts back the last marks and moves (moves on IMAP accounts; a Gmail move cannot be undone this way) |
| `mailgate doctor` | Reports what is set up and what an agent could still do outside mailgate |

## The policy

The policy is a JSON file at `~/.config/mailgate/policy.json` that only its owner can read. If the file contains a
key or a value that mailgate does not know, mailgate refuses the whole file. The server then offers only
`mail_policy`, which explains what is wrong.

```json
{
  "version": 1,
  "accounts": {
    "Work": {"uuid": "6F1C2A3B-0000-4000-8000-000000000001", "max": ["read", "flag", "organize", "draft", "send"]}
  },
  "default_profile": "assistant",
  "profiles": {
    "assistant": {
      "accounts": {
        "Work": {
          "capabilities": ["read", "flag", "organize", "draft", "send"],
          "mailboxes": {"mode": "only", "names": ["INBOX", "Clients"]},
          "overrides": {"Clients/Legal": ["read"]}
        }
      },
      "send": {"mode": "allowlist", "recipients": ["*@example.com"]}
    }
  },
  "save_folder": "~/Downloads/mailgate",
  "limits": {"page_size": 25, "max_page_size": 100, "max_body_chars": 20000, "sends_per_hour": 10}
}
```

The top-level `accounts` block sets the upper limit for every profile. It lists the accounts agents may ever see,
pins each one to the identifier Mail uses for it, and gives the most any profile may do there. A profile can narrow
that limit and can never go beyond it. Each agent app picks a profile with `--profile` when it starts the server, so
the Claude desktop app might use one that writes drafts and Codex one that only reads. An agent with a shell can
start the server with a different profile, which means profiles keep one use apart from another and do not give
agents different levels of trust.

**Capabilities.** Each capability in the table allows one kind of action, and every capability other than `read`
needs `read` on the same message.

| Capability | Allows | Comparable to |
|---|---|---|
| `read` | Listing accounts and mailboxes, searching, reading messages and threads, listing attachments | Gmail `readonly`, Microsoft `Mail.Read` |
| `save` | Saving an attachment into `save_folder` | |
| `flag` | Marking read or unread, flagging | |
| `organize` | Moving messages between visible mailboxes, creating a mailbox | Microsoft `Mail.ReadWrite` |
| `draft` | Writing drafts, reply drafts and forward drafts | |
| `send` | Sending a draft, under the send rules | Gmail `send`, Microsoft `Mail.Send` |
| `trash` | Moving messages to Trash, after confirmation | |

**Mailboxes.** The `mailboxes` setting either makes visible `only` the listed mailboxes, or makes visible
`all_except` them. A name also covers the mailboxes below it, except `INBOX`, which covers only the inbox. Names are
written as Mail shows them. The `overrides` setting gives one mailbox, together with the mailboxes below it,
capabilities of its own. A message is visible only when every mailbox it belongs to is visible, and the profile may
do on it only what all of those mailboxes allow.

Gmail stores each message once and shows folders as labels, so mailgate works out which mailboxes a Gmail message
belongs to in a fixed order. A message belongs to its INBOX and user labels. If it has neither, it belongs to
Gmail's own labels (Important, Starred, Sent, Spam, Trash, Drafts). If it has no label at all, it belongs to All
Mail. As a result, Gmail's Important label does not hide inbox mail, and hiding a user label hides every message that
carries it.

**Sending.** The `send` mode sets how agents send mail on accounts whose capabilities include `send`:

| Mode | Behaviour |
|---|---|
| `draft_only` (default) | There is no send tool; agents write drafts and the owner sends them from Mail. |
| `confirm` | Every send shows the confirmation dialog. |
| `allowlist` | A draft whose recipients all match `recipients` (an address, or `*@domain`) is sent without asking; any other draft shows the dialog. |

`sends_per_hour` caps sends in every mode.

## Tools

The server always offers `mail_policy`, and offers each of the other tools only when the active profile grants that
tool's capability somewhere. Tools refer to messages by handles, which the search and thread tools return, and no
tool selects a message by its subject.

| Tool | Capability | Does |
|---|---|---|
| `mail_policy` | none | Says what the agent may do, and what is wrong with the policy if it cannot be used |
| `mail_accounts`, `mail_mailboxes` | `read` | List the visible accounts and mailboxes |
| `mail_search` | `read` | Searches by text, sender, recipient, subject, dates, read and flagged state, attachments; newest first, in pages |
| `mail_get`, `mail_thread`, `mail_attachments` | `read` | Read one message as plain text, its conversation, its attachment names |
| `mail_save_attachment` | `save` | Saves one attachment into `save_folder`, never overwriting |
| `mail_mark` | `flag` | Marks messages read or unread, flagged or not |
| `mail_move`, `mail_create_mailbox` | `organize` | Move messages, create a mailbox |
| `mail_draft`, `mail_draft_reply`, `mail_draft_forward`, `mail_drafts` | `draft` | Write and list drafts; nothing is sent |
| `mail_send` | `send` | Sends a draft under the send rules |
| `mail_trash` | `trash` | Moves messages to Trash after the owner confirms |

## How it works

mailgate reads Mail's own index of messages for lists and searches, opening
`~/Library/Mail/V10/MailData/Envelope Index` read-only, and it reads Mail's message files for bodies. On the
development Mac, listing the newest 50 messages of an 86,525-message inbox took 0.05 s through the index and 42 s
through Mail's scripting. Every change goes through a fixed script that ships with mailgate and receives its values
as arguments, so no text from an agent or an email can become code. After each change, mailgate reads the index
again and reports what actually happened. A journal records the state before each change, so marks and moves can be
put back.

The server checks the policy on every call. A narrower policy takes effect at the next call. A wider one needs the
agent app to restart, because the app keeps the tool list it received when it started.

## Known limits

- **Moves on Gmail add a label.** Mail's scripting cannot take a label off a Gmail message without moving the
  message to Trash. On Gmail, `mail_move` therefore adds the target label, keeps the old one, and tells the agent so.
- **Drafts and sends open a compose window for about a second.** mailgate cannot keep the window hidden, because a
  hidden compose window did not save drafts on an IMAP account and Mail cannot close hidden windows.
- **Reply and forward drafts are written by mailgate.** They quote the original message as text. A forward does not
  carry the original's attachments, and mailgate says so. `mail_send` refuses a draft that has attachments, so a
  draft like that has to be sent from Mail.
- **Sent text is the text the dialog shows.** mailgate sends the draft's plain text with invisible characters
  removed, so joined emoji and the zero-width joiners some scripts need lose those characters.
- **Full Disk Access is required** for the app that runs mailgate, and it is a broad permission.
- **Mail's index is undocumented.** At start, mailgate checks that every column it uses exists, and it stops with a
  clear message if a macOS update has changed them.

## Development

```bash
uv sync
uv run pytest -q                       # unit tests, on an in-memory Mail
uv run ruff check src tests tools
uv run python tools/check_tree.py      # before every push: no real addresses, account names, tokens or mail files
```

Tests against the real Mail run only when you switch them on with their pytest marker, and each one acts only in
the account and mailbox its environment variables name:

| Marker | Needs | Does |
|---|---|---|
| `live` | `MAILGATE_LIVE_ACCOUNTS=a,b` | Reads with two accounts exposed and checks that every other account stays invisible |
| `live_write` | `MAILGATE_TEST_ACCOUNT`, and `MAILGATE_TEST_DRAFTS=Drafts` for an account with real mail | Creates mailboxes, marks, moves and drafts only inside that account's `mailgate-test` mailbox |
| `live_send` | `MAILGATE_TEST_ACCOUNT`, a person at the Mac | Sends one email to the account's own address and moves one draft to Trash, through the dialogs |

The design is described in [docs/design.md](docs/design.md), and the plan and progress are tracked in
[program/STATUS.md](program/STATUS.md). mailgate is released under the MIT licence and is not affiliated with Apple.
