export function StatusDot({ ok }) {
  return <span className={ok ? 'dot ok' : 'dot down'} aria-label={ok ? 'Online' : 'Offline'} />;
}
