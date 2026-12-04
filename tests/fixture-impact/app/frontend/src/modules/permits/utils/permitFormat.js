const dateTime = new Intl.DateTimeFormat('en-US', { dateStyle: 'medium', timeStyle: 'short' });

export function usePermitFormat() {
  return r => [r.number, r.applicant, r.phone].map(c => (c instanceof Date ? dateTime.format(c) : c));
}
