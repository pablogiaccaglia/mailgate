// Marks one message read or unread and flagged or unflagged. An empty value leaves that state unchanged.
// argv: account name, mailbox path, message id, read ("1", "0" or ""), flagged ("1", "0" or "")
function run(argv) {
  const Mail = Application("Mail");
  const m = Mail.accounts.byName(argv[0]).mailboxes.byName(argv[1]).messages.byId(parseInt(argv[2], 10));
  if (argv[3] !== "") m.readStatus = argv[3] === "1";
  if (argv[4] !== "") m.flaggedStatus = argv[4] === "1";
  return JSON.stringify({read: m.readStatus(), flagged: m.flaggedStatus()});
}
