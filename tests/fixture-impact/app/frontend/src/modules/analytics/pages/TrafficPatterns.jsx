import { DataTable } from '../../../components';
import { useVolumes } from '../hooks/useVolumes';
import { hourlyPattern } from '../utils/hourlyPattern';

// Traffic patterns: how volume rises and falls over a weekday, per corridor.
export function TrafficPatterns() {
  const volumes = useVolumes();
  const pattern = hourlyPattern(volumes);
  return (
    <main>
      <h1>Traffic patterns</h1>
      <DataTable label="Volume by hour" head={['Hour', 'Vehicles', 'Share']} rows={pattern.map(p => [p.hour, p.count, `${p.share}%`])} />
    </main>
  );
}
