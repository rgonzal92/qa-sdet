import { agencyZone } from '../state/agency';

// A detector's last-seen time as the lists show it; null when it never reported.
export function formatLastSeen(iso: string | null): string {
  if (!iso) return '';
  return new Date(iso).toISOString().slice(0, 16).replace('T', ' ') + ' UTC';
}
