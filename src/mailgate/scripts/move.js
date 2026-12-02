// Moves one message to another mailbox of the same account.
// argv: account name, mailbox path the message is addressed through, message id, target mailbox path
function run(argv) {
  const Mail = Application("Mail");
  const account = Mail.accounts.byName(argv[0]);
  const m = account.mailboxes.byName(argv[1]).messages.byId(parseInt(argv[2], 10));
  const target = account.mailboxes.byName(argv[3]);
  target.name();  // fails here, before any change, when the target does not exist
  Mail.move(m, {to: target});
  return JSON.stringify({moved: true});
}
