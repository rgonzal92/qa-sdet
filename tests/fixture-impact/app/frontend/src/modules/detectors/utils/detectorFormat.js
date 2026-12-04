import { useTerms } from '../../../state/terms';

// Detectors name their detectors in the agency's own words.
export function useDetectorFormat() {
  const terms = useTerms();
  return r => [r.id, r.lane, r.occupancy].map((c, i) => (i === 0 ? terms.detector(c) : c));
}
