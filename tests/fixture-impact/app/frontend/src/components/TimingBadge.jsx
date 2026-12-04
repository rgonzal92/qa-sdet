import { useTerms } from '../state/terms';

// The timing pattern a signal runs now, as a small pill.
export function TimingBadge({ pattern }) {
  const terms = useTerms();
  return <span className="badge">{terms.timing(pattern)}</span>;
}
