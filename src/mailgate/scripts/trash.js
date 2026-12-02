// Moves one message to its account's Trash (Mail's delete; on Gmail this removes it from every label).
// argv: account name, mailbox path the message is addressed through, message id
function run(argv) {
  const Mail = Application("Mail");
  const m = Mail.accounts.byName(argv[0]).mailboxes.byName(argv[1]).messages.byId(parseInt(argv[2], 10));
  m.subject();  // fails here, before any change, when the message is not there
  Mail.delete(m);
  return JSON.stringify({trashed: true});
}
