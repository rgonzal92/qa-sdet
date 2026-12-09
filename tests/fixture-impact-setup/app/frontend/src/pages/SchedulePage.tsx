import { useEffect, useState } from 'react';
import { loadSchedule, ScheduleEntry } from '../api/schedule';

// The daily schedule of one device: at each time, the program the device switches to.
export function SchedulePage({ deviceId }: { deviceId: string }) {
  const [entries, setEntries] = useState<ScheduleEntry[]>([]);
  useEffect(() => { loadSchedule(deviceId).then(setEntries); }, [deviceId]);
  return (
    <ul aria-label="Schedule">
      {entries.map((e) => (
        <li key={e.time}>{e.time} Program {e.programNumber} ({e.cycleLength} s)</li>
      ))}
    </ul>
  );
}
