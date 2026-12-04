// The served twin of tests/fixture-impact/app/frontend/src: the same behaviour in plain browser JS.
const q = new URLSearchParams(location.search);
const agency = q.get('agency') || 'north';
const role = q.get('role') || 'admin';
let current = { patternLabel: 'Pattern' };
const nav = ['settings', 'signals', 'intersection', 'schedule', 'reports', 'audit'];

function link(page) { return `${page}.html?agency=${agency}&role=${role}`; }
function api(path, opts = {}) {
  const sep = path.includes('?') ? '&' : '?';
  return fetch(`/api/${path}${sep}agency=${agency}`, { ...opts, headers: { 'Content-Type': 'application/json', 'X-Role': role } });
}
function patternName(n) { return `${current.patternLabel || 'Pattern'} ${n}`; }
function describeSlot(s) { return `${s.start}–${s.end}: ${patternName(s.pattern)}`; }
function patternBadge(n) { return `<span class="badge">${patternName(n)}</span>`; }
function dataTable(label, head, rows) {
  return `<table aria-label="${label}"><thead><tr>${head.map(h => `<th>${h}</th>`).join('')}</tr></thead>` +
    `<tbody>${rows.map(r => `<tr>${r.map(c => `<td>${c}</td>`).join('')}</tr>`).join('')}</tbody></table>`;
}
async function start(title, render) {
  current = await (await api('agency-settings')).json();
  document.title = `${title} · ${agency}`;
  document.body.innerHTML = `<nav>${nav.map(p => `<a href="${link(p)}">${p}</a>`).join(' | ')}</nav>` +
    `<p>Agency: <b>${agency}</b>, role: ${role}</p><h1>${title}</h1><main></main>`;
  await render(document.querySelector('main'));
}
