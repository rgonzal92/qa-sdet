import { getSignals, getSchedule } from '../api/signals';

export default function Summary() {
  return <section aria-label="Summary"><p>{getSignals().length} intersections, {getSchedule().length} schedule slots</p></section>;
}
