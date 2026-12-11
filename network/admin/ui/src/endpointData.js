export function linkedTo(hostName, ruleHost) {
  if (!hostName || !ruleHost) return false;
  return hostName === ruleHost || (hostName.startsWith('*.') && ruleHost.replace(/^\*\./, '').endsWith(hostName.slice(1)));
}
export function cleanDraft(draft) {
  const strip = (obj) => Object.fromEntries(Object.entries(obj).filter(([, v]) => v !== '' && v !== undefined));
  return { hosts: draft.hosts.map(strip), endpoints: draft.endpoints.map(strip) };
}
export function suggestId(row) {
  const parts = row.path.split('/').filter((p) => p && p !== '{id}').slice(-2);
  return `${row.host.split('.').slice(-2, -1)[0] || row.host}-${parts.join('-')}`.toLowerCase().replace(/[^a-z0-9_.-]+/g, '-').slice(0, 60);
}
