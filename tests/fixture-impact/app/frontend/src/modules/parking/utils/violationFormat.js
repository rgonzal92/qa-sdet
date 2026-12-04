const dateTime = new Intl.DateTimeFormat('en-US', { dateStyle: 'medium', timeStyle: 'short' });

export function useViolationFormat() {
  return r => [r.plate, r.zone, r.fine].map(c => (c instanceof Date ? dateTime.format(c) : c));
}
