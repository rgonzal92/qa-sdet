import { useState } from 'react';
import { loadLog } from '../api/commands';

// What was sent to the device and when: read-only.
export function DeviceLog({ deviceId }: { deviceId: string }) {
  const [lines] = useState(() => loadLog(deviceId));
  return <ol aria-label="Device log">{lines.map((l) => <li key={l.at}>{l.at} {l.text}</li>)}</ol>;
}
