const dateTime = new Intl.DateTimeFormat('en-US', { dateStyle: 'medium', timeStyle: 'short' });

export function useClosureFormat() {
  return r => [r.road, r.from, r.to, r.kind].map(c => (c instanceof Date ? dateTime.format(c) : c));
}
