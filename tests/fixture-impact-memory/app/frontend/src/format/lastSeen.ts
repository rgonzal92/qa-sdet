import { agencyZone } from '../state/agency';

// A detector's last-seen time as the lists show it; null when it never reported.
export function formatLastSeen(iso: string | null): string {
  if (!iso) return 'Never';
  return new Intl.DateTimeFormat('en-US', { timeZone: agencyZone(), dateStyle: 'short', timeStyle: 'short', timeZoneName: 'short' }).format(new Date(iso));
}
