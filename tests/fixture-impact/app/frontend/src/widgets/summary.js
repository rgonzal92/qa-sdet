import { getSignals, getSchedule } from '../api/signals';
import { useTerms } from '../state/terms';

export default function Summary() {
  const terms = useTerms();
  return (
    <section aria-label="Summary">
      <p>{getSignals().length} intersections on {terms.corridor(1)}, {getSchedule().length} schedule slots</p>
    </section>
  );
}
