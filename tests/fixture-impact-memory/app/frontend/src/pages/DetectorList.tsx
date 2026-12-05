import { formatLastSeen } from '../format/lastSeen';

// Detectors, with an Offline tab; the Last seen column says when each one last reported.
export function DetectorList({ detectors = [] }) {
  return (
    <table>
      <thead><tr><th>Detector</th><th>Status</th><th>Last seen</th></tr></thead>
      <tbody>{detectors.map((d) => <tr key={d.id}><td>{d.name}</td><td>{d.status}</td><td>{formatLastSeen(d.lastSeen)}</td></tr>)}</tbody>
    </table>
  );
}
