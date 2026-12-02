// Lists Mail's accounts: name, identifier, type, enabled state and addresses. No arguments.
function run(argv) {
  const Mail = Application("Mail");
  const accts = Mail.accounts;
  const names = accts.name(), ids = accts.id(), types = accts.accountType(), enabled = accts.enabled();
  const addresses = accts.emailAddresses();
  const out = [];
  for (let i = 0; i < names.length; i++) {
    out.push({name: names[i], id: ids[i], type: String(types[i]), enabled: enabled[i], addresses: addresses[i] || []});
  }
  return JSON.stringify(out);
}
