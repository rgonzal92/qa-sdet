import { LINE_PATTERNS } from '../map/linePatterns';

// The map's legend: which dash pattern means what.
export function PatternLegend() {
  return (
    <ul aria-label="Legend">
      {Object.entries(LINE_PATTERNS).map(([kind, dash]) => (
        <li key={kind}><svg width="40" height="6"><line x1="0" y1="3" x2="40" y2="3" strokeDasharray={dash.join(' ')} /></svg> {kind}</li>
      ))}
    </ul>
  );
}
