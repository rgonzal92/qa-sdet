const dateTime = new Intl.DateTimeFormat('en-US', { dateStyle: 'medium', timeStyle: 'short' });

export function useWorkOrderFormat() {
  return r => [r.id, r.asset, r.due].map(c => (c instanceof Date ? dateTime.format(c) : c));
}
