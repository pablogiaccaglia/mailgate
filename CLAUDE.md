# Rules for agents working in mailgate

mailgate is meant to become a public repository, so write everything as if anyone can read it. Before you
start any work, read `program/STATUS.md`, which holds the plan, the table of steps, the decisions taken so far
and the open questions. Update it after every task you finish. Private facts needed to resume work (which Mail
account is the test account, who the first users are) live in `program/LOCAL.md`, which git ignores.

## Private data

- Never commit an email address other than one at `example.com`, `example.org` or `example.net`, the name of a
  real Mail account, a mailbox name taken from a real account, a message, a subject line, or a path inside the
  user's home folder. Test fixtures are invented.
- Before every push, run `uv run python tools/check_tree.py`. It reads the Mail account names and addresses on
  this Mac at run time and refuses any of them, any other address, mail files and tokens.
- Logs and audit files are written outside the repository (`~/.local/state/mailgate`).

## Mail safety

- Live tests that change anything (`live_write`, `live_send`) act only on the account named by the environment
  variable `MAILGATE_TEST_ACCOUNT`, only inside its mailbox `mailgate-test`, and send only to that account's
  own address. Every other account is read-only for development, and reading is limited to what a step needs.
- Do not disable or change the Apple Mail plugin already installed for Claude Code and Codex, and do not change
  macOS privacy settings (Automation, Full Disk Access), unless Pablo says so for that change.
- Mail handles script requests one at a time, and stopping the calling process does not stop a request inside
  Mail. Never run an unbounded query on a large mailbox (for example a `whose` filter over a 90,000-message
  inbox): it blocks every later request until it finishes.

## Code rules

- Every script that talks to Mail is a fixed file in `src/mailgate/scripts/`. Values reach it as arguments
  (`on run argv`), never spliced into script text.
- Every tool call passes through the gate in `src/mailgate/gate.py`; no tool calls the backend directly.
- The policy fails closed: an unknown key, capability or account leaves only `mail_policy` exposed.

## Done means

- The test suite (`uv run pytest -q`) and the linter (`uv run ruff check src tests tools`) both pass.
- No unit test reaches Mail. Tests that do are marked `live`, `live_write` or `live_send` and run only when
  someone asks for them.
- A new capability or tool has fixture vectors in `tests/vectors/` covering an allowed target, a target out of
  scope and an unlisted account.
