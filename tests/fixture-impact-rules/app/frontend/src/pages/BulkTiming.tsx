import { useState } from 'react';
import { session } from '../session';
import { canOverride, validateMaxGreen } from '../rules/timing';
import { saveTiming } from '../api/timing';

// Several signals at once: one max green override applied to every selected signal.
export function BulkTiming() {
  const s = session();
  const [value, setValue] = useState('');
  if (!canOverride(s)) return <p>Bulk timing is not available.</p>;
  const apply = () => validateMaxGreen(s, Number(value)) ?? saveTiming({ maxGreen: Number(value), bulk: true });
  return <section><label>Max green for selected<input value={value} onChange={(e) => setValue(e.target.value)} /></label><button onClick={apply}>Apply</button></section>;
}
