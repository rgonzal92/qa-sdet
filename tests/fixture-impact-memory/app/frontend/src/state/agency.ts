// The signed-in agency's IANA time zone, from its settings.
export function agencyZone(): string {
  return (window as any).__agency?.timeZone ?? 'UTC';
}
