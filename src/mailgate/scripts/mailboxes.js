// Lists every mailbox path of one account, nested ones as "Parent/Child". Mail's index only knows mailboxes that
// hold a message, so a new, empty mailbox is found here.
//
// On Gmail and on IMAP servers such as Aruba, Mail returns an account's mailboxes as one flat list of short names
// (Gmail's "Drafts" appears as "Drafts", not "[Gmail]/Drafts"), so each path is built from the mailbox's chain of
// containers. That full path is the one Mail's index stores and the one `mailboxes.byName` accepts.
// argv: account name
function run(argv) {
  const Mail = Application("Mail");
  const seen = new Set();
  const out = [];
  function isMailbox(obj) {
    try { obj.account(); return true; } catch (e) { return false; }  // an account has no `account` property
  }
  function pathOf(mailbox) {
    const parts = [mailbox.name()];
    let current = mailbox;
    for (let depth = 0; depth < 32; depth++) {
      const parent = current.container();
      if (!isMailbox(parent)) break;
      parts.unshift(parent.name());
      current = parent;
    }
    return parts.join("/");
  }
  function walk(list) {
    const count = list.length;
    for (let i = 0; i < count; i++) {
      const path = pathOf(list[i]);
      if (seen.has(path)) continue;
      seen.add(path);
      out.push(path);
      walk(list[i].mailboxes);
    }
  }
  walk(Mail.accounts.byName(argv[0]).mailboxes);
  return JSON.stringify(out);
}
