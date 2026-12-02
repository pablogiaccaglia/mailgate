// Reads one message: plain-text content and recipients.
// argv: account name, mailbox path, message id (the row id in Mail's index).
function run(argv) {
  const Mail = Application("Mail");
  const mailbox = Mail.accounts.byName(argv[0]).mailboxes.byName(argv[1]);
  const m = mailbox.messages.byId(parseInt(argv[2], 10));
  const to = m.toRecipients.address();
  const cc = m.ccRecipients.address();
  return JSON.stringify({content: m.content(), to: to, cc: cc});
}
