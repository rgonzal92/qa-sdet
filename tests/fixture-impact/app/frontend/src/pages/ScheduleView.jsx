import { getSchedule } from '../api/signals';
import { describeSlot } from '../format/slots';
import { useTerms } from '../state/terms';

export function ScheduleView() {
  const terms = useTerms();
  return (
    <ul aria-label="Weekday schedule">
      {getSchedule().map(s => <li key={s.start}>{describeSlot(s, terms)}</li>)}
    </ul>
  );
}
