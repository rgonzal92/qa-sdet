import { formatLastSeen } from '../format/lastSeen';

export function DetectorDetail({ detector }) {
  return <dl><dt>Name</dt><dd>{detector.name}</dd><dt>Last seen</dt><dd>{formatLastSeen(detector.lastSeen)}</dd></dl>;
}
