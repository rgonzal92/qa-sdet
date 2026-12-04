const agency = () => new URLSearchParams(location.search).get('agency') || 'north';
const role = () => new URLSearchParams(location.search).get('role') || 'admin';

export function request(path, opts = {}) {
  const sep = path.includes('?') ? '&' : '?';
  return fetch(`/api/${path}${sep}agency=${agency()}`, {
    ...opts,
    headers: { 'Content-Type': 'application/json', 'X-Role': role() },
  }).then(r => r.json());
}
