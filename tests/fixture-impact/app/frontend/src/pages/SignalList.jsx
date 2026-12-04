import { getSignals } from '../api/signals';
import { DataTable, RunningBadge } from '../components';

export function SignalList() {
  const rows = getSignals();
  return (
    <DataTable
      label="Signals"
      head={['Intersection', 'Name', 'Running']}
      rows={rows.map(s => [<a href={`intersection.html?id=${s.id}`}>{s.id}</a>, s.name, <RunningBadge pattern={s.pattern} />])}
    />
  );
}
