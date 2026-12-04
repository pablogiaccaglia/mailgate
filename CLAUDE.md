# Rules for agents working in mailgate

mailgate is meant to become a public repository, so write everything on the assumption that anyone can read it. Before you
start any work, read `program/STATUS.md`. It holds the plan, the table of steps, the decisions taken so far
and the open questions, and you update it after every task you finish. The private facts needed to resume work, such as which Mail
account is the test account and who the first users are, live in `program/LOCAL.md`, which git ignores.

## Private data

- Never commit an email address unless it is at `example.com`, `example.org` or `example.net`. The same rule covers the name of a
  real Mail account, a mailbox name taken from a real account, a message, a subject line and a path inside the
  user's home folder. Test fixtures use invented data.
- Before every push, run `uv run python tools/check_tree.py`. The script reads the Mail account names and addresses on
  this Mac when it runs and refuses any of them. It also refuses any other address, mail files and tokens.
- Screenshots go in `docs/images/` and show only invented example data, because the tree check can read a PNG's text
  chunks but not what its pixels show.
- mailgate writes its logs and audit files outside the repository, in `~/.local/state/mailgate`.

## Mail safety

- Live tests that change anything (`live_write`, `live_send`) act only on the account named by the environment
  variable `MAILGATE_TEST_ACCOUNT`. They work only inside its mailbox `mailgate-test` and send only to that account's
  own address. During development every other account is read-only, and you read only what a step needs.
- Do not disable or change the Apple Mail plugin already installed for Claude Code and Codex. Do not change
  macOS privacy settings (Automation, Full Disk Access) either, unless Pablo approves that specific change.
- Mail handles script requests one at a time, and stopping the calling process does not stop a request already running inside
  Mail. Never run an unbounded query on a large mailbox, for example a `whose` filter over a 90,000-message
  inbox, because Mail blocks every later request until that query finishes.

## Code rules

- Every script that talks to Mail is a fixed file in `src/mailgate/scripts/`. Values reach the script as arguments
  (`on run argv`) and are never spliced into the script text.
- Every tool call passes through the gate in `src/mailgate/gate.py`, and no tool calls the backend directly. The
  one exception is the owner's settings panel in `src/mailgate/panel.py`: its tools change the policy rather than
  reach mail, are hidden from the model and need the panel's key, and a widening save still waits for the native
  dialog. Any change there keeps all of that.
- The policy fails closed. If the file has an unknown key or capability, an unpinned account or any other problem,
  only `mail_policy` stays exposed. An account the policy names but Mail lacks is ignored and reported.

## Done means

- The test suite (`uv run pytest -q`) and the linter (`uv run ruff check src tests tools`) both pass.
- No unit test reaches Mail. A test that does is marked `live`, `live_write` or `live_send`, and it runs only when
  someone asks for it.
- A new capability or tool comes with fixture vectors in `tests/vectors/`. They cover three cases: an allowed
  target, a target out of scope and an unlisted account. The settings panel's tools are the exception, because
  they act on the policy, not on mail; `tests/test_panel.py` covers them instead.
