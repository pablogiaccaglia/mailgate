// Lists every mailbox path of one account, nested ones as "Parent/Child". Mail's index only knows mailboxes that
// hold a message, so a new, empty mailbox is found here.
// argv: account name
function run(argv) {
  const Mail = Application("Mail");
  const out = [];
  function walk(list, prefix) {
    const names = list.name();
    for (let i = 0; i < names.length; i++) {
      const path = prefix ? prefix + "/" + names[i] : names[i];
      out.push(path);
      walk(list[i].mailboxes, path);
    }
  }
  walk(Mail.accounts.byName(argv[0]).mailboxes, "");
  return JSON.stringify(out);
}
