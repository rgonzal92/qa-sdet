import { PatternLegend, StatusDot } from '../../../components';
import { LINE_PATTERNS } from '../../../map/linePatterns';
import { useClosures } from '../hooks/useClosures';

// The network map: closures drawn with the dash pattern of their kind.
export function MapOverview() {
  const closures = useClosures();
  return (
    <main>
      <h1>Map</h1>
      <svg role="img" aria-label="Road network">
        {closures.map(c => <polyline key={c.id} points={c.points} strokeDasharray={LINE_PATTERNS[c.kind].join(' ')} />)}
      </svg>
      <PatternLegend />
      <StatusDot ok={closures.length < 50} />
    </main>
  );
}
