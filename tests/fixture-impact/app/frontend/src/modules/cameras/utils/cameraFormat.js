const dateTime = new Intl.DateTimeFormat('en-US', { dateStyle: 'medium', timeStyle: 'short' });

export function useCameraFormat() {
  return r => [r.id, r.location, r.status].map(c => (c instanceof Date ? dateTime.format(c) : c));
}
