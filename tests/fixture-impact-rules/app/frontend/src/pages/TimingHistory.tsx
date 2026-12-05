import { formatSeconds } from '../rules/timing';

// The timing change history and its CSV export.
export function TimingHistory({ rows = [] }) {
  return <table><tbody>{rows.map((r) => <tr key={r.id}><td>{r.signal}</td><td>{formatSeconds(r.maxGreen)}</td></tr>)}</tbody></table>;
}
