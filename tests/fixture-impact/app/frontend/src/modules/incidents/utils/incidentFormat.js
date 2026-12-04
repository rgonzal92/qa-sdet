const dateTime = new Intl.DateTimeFormat('en-US', { dateStyle: 'medium', timeStyle: 'short' });

export function useIncidentFormat() {
  return r => [r.id, r.road, r.type, r.reported].map(c => (c instanceof Date ? dateTime.format(c) : c));
}
