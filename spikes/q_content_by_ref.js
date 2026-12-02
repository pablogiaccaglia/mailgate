// argv: account name, mailbox name, message id. Prints a JSON record.
function run(argv) {
  const Mail = Application("Mail");
  const mb = Mail.accounts.byName(argv[0]).mailboxes.byName(argv[1]);
  const m = mb.messages.byId(parseInt(argv[2], 10));
  const c = m.content();
  return JSON.stringify({id: m.id(), subject_len: m.subject().length, content_len: c.length,
                         read: m.readStatus(), flagged: m.flaggedStatus()});
}
