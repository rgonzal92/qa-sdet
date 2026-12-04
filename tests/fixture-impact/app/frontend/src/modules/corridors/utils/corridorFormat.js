import { useTerms } from '../../../state/terms';

// Corridors name their corridors in the agency's own words.
export function useCorridorFormat() {
  const terms = useTerms();
  return r => [r.name, r.length, r.signals].map((c, i) => (i === 0 ? terms.corridor(c) : c));
}
