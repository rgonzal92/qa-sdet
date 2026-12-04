const dateTime = new Intl.DateTimeFormat('en-US', { dateStyle: 'medium', timeStyle: 'short' });

export function useAlertFormat() {
  return r => [r.when, r.severity, r.message].map(c => (c instanceof Date ? dateTime.format(c) : c));
}
