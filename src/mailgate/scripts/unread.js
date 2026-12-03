// Reports Mail's unread count of every mailbox of one account, keyed by the same paths as mailboxes.js.
// Totals are not read: counting a large mailbox through scripts takes tens of seconds, an unread count does not.
// argv: account name
function run(argv) {
  const Mail = Application("Mail");
  const seen = new Set();
  const out = {};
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
      out[path] = list[i].unreadCount();
      walk(list[i].mailboxes);
    }
  }
  walk(Mail.accounts.byName(argv[0]).mailboxes);
  return JSON.stringify(out);
}
