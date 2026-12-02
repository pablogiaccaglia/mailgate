# mailgate

mailgate lets AI agents use Apple Mail on a Mac within limits the mailbox owner sets. The owner chooses, account by
account, what agents may do (read, mark, organise, write drafts, send, move to Trash) and which mailboxes they can
see. Everything else does not exist for the agent: a tool the policy does not allow is not offered, and messages
outside the visible accounts and mailboxes are never returned. Sending and moving to Trash can require the owner to
click a confirmation dialog that the agent cannot answer.

mailgate is an MCP server, the protocol agent apps use to call tools. It works with Claude Code, Codex and the
Claude desktop app, and with every account Apple Mail holds, including IMAP accounts such as Aruba that have no
official connector of their own.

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

mailgate is built against two risks: an agent that makes a mistake, and an agent misled by the text of an email
(prompt injection: a message that contains instructions aimed at the agent). How firmly the limits hold depends on
whether the agent also has a shell on the same Mac.

| Agent app | What the policy guarantees |
|---|---|
| Claude desktop app | Every limit holds: the agent has no shell, so mailgate is its only way to Mail. The Claude app needs Full Disk Access to read Mail's index, and every other extension inside the Claude app shares that access. |
| Claude Code, Codex | Forbidden tools are absent and the scope is enforced inside mailgate, which stops mistakes. An agent determined to go around mailgate can still use its shell: run its own scripts against Mail, read the mail files, or edit the policy file, because the terminal holds the same macOS permissions. `mailgate doctor` says which apps hold them. |
| ChatGPT | Not supported: ChatGPT reaches only servers on the internet, not one on the Mac. |

Three more measures apply to every agent:

- **Mail text is marked as untrusted.** Every field that carries text written by a sender ends in `_untrusted`,
  and the tool descriptions tell the agent to treat it as data. Bodies are returned as plain text, without
  scripts, remote images, link targets or text hidden by styling.
- **Sending and Trash ask the owner.** Depending on the policy, a native dialog shows the sender, every recipient
  and the start of the text before an email goes out, and lists the messages before they go to Trash. Only a click
  counts; Cancel or two minutes without an answer refuse. The two tools also carry the marker with which Claude Code
  asks the person before every call.
- **Everything is logged.** Every call adds a line to `~/.local/state/mailgate/audit.jsonl` (tool, decision,
  reason, message handles), never a subject, an address or a body. `mailgate log` shows it.

## Getting started without a terminal

Someone comfortable with a terminal runs the installer once (the next section); after that, everything happens in
windows.

1. **Choose what agents may do.** The installer asks, for each Mail account, one of five choices: not visible,
   read only, read and write drafts, assistant (read, mark, organise, draft, save attachments), or full (also send
   and move to Trash, each after your confirmation).
2. **Give the agent app Full Disk Access.** In System Settings, Privacy & Security, Full Disk Access, turn on the
   Claude app (or your terminal). mailgate reads Mail's own index of messages, which macOS protects.
3. **Allow Mail control once.** The first time an agent uses mailgate, macOS asks whether the app may control Mail:
   click Allow.
4. **Change the choices later** by double-clicking **mailgate Settings** in the Applications folder of your home
   folder. A page opens in the browser with each account, its mailboxes as checkboxes, the sending rules and recent
   agent activity. A change that gives agents more access asks you to confirm it before it is saved; restart the
   agent app afterwards so it sees the new tools.

## Getting started from a terminal

mailgate needs macOS with Apple Mail set up, and installs with [uv](https://docs.astral.sh/uv/).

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

The policy is a JSON file at `~/.config/mailgate/policy.json`, readable only by its owner. mailgate refuses a file
with any unknown key or value: the server then offers only `mail_policy`, which explains what is wrong.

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

The top-level `accounts` block is the ceiling: the accounts agents may ever see, each pinned to Mail's identifier
for it, with the most any profile may do there. A profile narrows the ceiling and never exceeds it. Agent apps pick a
profile with `--profile` when they start the server (Claude desktop app with drafts, Codex read only, and so on);
because an agent with a shell can start the server with another profile, profiles separate uses, not trust levels.

**Capabilities.** Every capability other than `read` needs `read` on the same message.

| Capability | Allows | Comparable to |
|---|---|---|
| `read` | Listing accounts and mailboxes, searching, reading messages and threads, listing attachments | Gmail `readonly`, Microsoft `Mail.Read` |
| `save` | Saving an attachment into `save_folder` | |
| `flag` | Marking read or unread, flagging | |
| `organize` | Moving messages between visible mailboxes, creating a mailbox | Microsoft `Mail.ReadWrite` |
| `draft` | Writing drafts, reply drafts and forward drafts | |
| `send` | Sending a draft, under the send rules | Gmail `send`, Microsoft `Mail.Send` |
| `trash` | Moving messages to Trash, after confirmation | |

**Mailboxes.** `mailboxes` makes either `only` the listed mailboxes visible or `all_except` them; a name covers the
mailboxes below it, except `INBOX`, which covers only the inbox. Names are the ones Mail shows. `overrides` gives one
mailbox, and those below it, its own capabilities. A message is visible only when every mailbox it belongs to is
visible, and the profile may do on it only what every one of those mailboxes allows.

Gmail stores each message once and expresses folders as labels. A Gmail message belongs to its INBOX and user
labels; only when it has none, to Gmail's own labels (Important, Starred, Sent, Spam, Trash, Drafts); only when it
has no label at all, to All Mail. So Gmail's Important label does not hide inbox mail, and hiding a user label hides
every message that carries it.

**Sending.** The `send` mode applies to accounts whose capabilities include `send`:

| Mode | Behaviour |
|---|---|
| `draft_only` (default) | There is no send tool; agents write drafts and the owner sends them from Mail. |
| `confirm` | Every send shows the confirmation dialog. |
| `allowlist` | A draft whose recipients all match `recipients` (an address, or `*@domain`) is sent without asking; any other draft shows the dialog. |

`sends_per_hour` caps sends in every mode.

## Tools

`mail_policy` is always offered; the others only when the active profile grants their capability somewhere.
Messages are named by handles that search and thread tools return; no tool picks a message by its subject.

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

mailgate reads Mail's own index of messages (`~/Library/Mail/V10/MailData/Envelope Index`, opened read-only) for
lists and searches, and Mail's message files for bodies. On the development Mac, listing the newest 50 messages of
an 86,525-message inbox took 0.05 s this way and 42 s through Mail's scripting. Every change goes through a fixed
script that ships with mailgate, with values passed as arguments, so no text from an agent or an email can become
code. After each change mailgate reads the index again and reports what actually happened, and a journal records
the state before the change so marks and moves can be put back.

The server checks the policy on every call. Narrowing the policy takes effect at the next call; widening it needs the
agent app to restart, because the app keeps the tool list it received at start.

## Known limits

- **Moves on Gmail add a label.** Mail's scripting cannot take a label off a Gmail message without moving it to
  Trash, so `mail_move` on Gmail adds the target label, keeps the old one, and says so.
- **Drafts and sends open a compose window for about a second.** A hidden compose window did not save drafts on an
  IMAP account, and Mail cannot close hidden ones.
- **Reply and forward drafts are written by mailgate.** They quote the original as text; a forward does not carry
  the original's attachments, and says so. `mail_send` refuses a draft that has attachments: send it from Mail.
- **Full Disk Access is required** for the app that runs mailgate, and it is a broad permission.
- **Mail's index is undocumented.** mailgate checks at start that every column it uses exists and stops with a clear
  message if a macOS update changes it.

## Development

```bash
uv sync
uv run pytest -q                       # unit tests, on an in-memory Mail
uv run ruff check src tests tools
uv run python tools/check_tree.py      # before every push: no real addresses, account names, tokens or mail files
```

Tests against the real Mail are opt-in and act only where told:

| Marker | Needs | Does |
|---|---|---|
| `live` | `MAILGATE_LIVE_ACCOUNTS=a,b` | Reads with two accounts exposed and checks that every other account stays invisible |
| `live_write` | `MAILGATE_TEST_ACCOUNT`, and `MAILGATE_TEST_DRAFTS=Drafts` for an account with real mail | Creates mailboxes, marks, moves and drafts only inside that account's `mailgate-test` mailbox |
| `live_send` | `MAILGATE_TEST_ACCOUNT`, a person at the Mac | Sends one email to the account's own address and moves one draft to Trash, through the dialogs |

The design is in [docs/design.md](docs/design.md) and the plan and progress in
[program/STATUS.md](program/STATUS.md). mailgate is released under the MIT licence; it is not affiliated with Apple.
