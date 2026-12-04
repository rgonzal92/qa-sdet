const dateTime = new Intl.DateTimeFormat('en-US', { dateStyle: 'medium', timeStyle: 'short' });

export function useSignMessageFormat() {
  return r => [r.sign, r.text, r.until].map(c => (c instanceof Date ? dateTime.format(c) : c));
}
