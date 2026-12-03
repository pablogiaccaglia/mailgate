// Reads one message: plain-text content, recipients (To, Cc and Bcc) and attachment names.
// argv: account name, mailbox path, message id (the row id in Mail's index).
function run(argv) {
  const Mail = Application("Mail");
  const mailbox = Mail.accounts.byName(argv[0]).mailboxes.byName(argv[1]);
  const m = mailbox.messages.byId(parseInt(argv[2], 10));
  const to = m.toRecipients.address();
  const cc = m.ccRecipients.address();
  const bcc = m.bccRecipients.address();
  const attachments = m.mailAttachments.name();
  return JSON.stringify({content: m.content(), to: to, cc: cc, bcc: bcc, attachments: attachments});
}
