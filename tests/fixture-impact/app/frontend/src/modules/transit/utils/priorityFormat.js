import { useTerms } from '../../../state/terms';

// Transit priority name their detectors in the agency's own words.
export function usePriorityFormat() {
  const terms = useTerms();
  return r => [r.route, r.intersection, r.granted].map((c, i) => (i === 0 ? terms.detector(c) : c));
}
