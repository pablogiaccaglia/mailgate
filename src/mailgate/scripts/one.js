// Reads the listing fields of one message by direct reference, with the same fields and order as page.applescript:
// [id, RFC message id, subject, sender, date received (seconds since 1970), read, flagged, attachment count]
// Fails when the message is not in that mailbox.
// argv: account name, mailbox path the message is addressed through, message id
function run(argv) {
  const Mail = Application("Mail");
  const m = Mail.accounts.byName(argv[0]).mailboxes.byName(argv[1]).messages.byId(parseInt(argv[2], 10));
  return JSON.stringify([m.id(), m.messageId(), m.subject(), m.sender(), m.dateReceived().getTime() / 1000,
    m.readStatus() ? 1 : 0, m.flaggedStatus() ? 1 : 0, m.mailAttachments.length]);
}
