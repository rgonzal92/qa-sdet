const dateTime = new Intl.DateTimeFormat('en-US', { dateStyle: 'medium', timeStyle: 'short' });

export function useEventFormat() {
  return r => [r.name, r.venue, r.starts].map(c => (c instanceof Date ? dateTime.format(c) : c));
}
