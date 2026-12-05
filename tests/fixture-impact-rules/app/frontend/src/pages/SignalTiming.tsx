import { useState } from 'react';
import { session } from '../session';
import { canOverride, validateMaxGreen, validateWalk } from '../rules/timing';
import { saveTiming } from '../api/timing';

// One signal's timing: walk time, and the max green override when the tenant and role allow it.
export function SignalTiming() {
  const s = session();
  const [walk, setWalk] = useState('7');
  const [maxGreen, setMaxGreen] = useState('');
  const [error, setError] = useState<string | null>(null);
  const save = () => {
    const problem = validateWalk(Number(walk)) ?? (maxGreen ? validateMaxGreen(s, Number(maxGreen)) : null);
    setError(problem);
    if (!problem) saveTiming({ walk: Number(walk), maxGreen: maxGreen ? Number(maxGreen) : null });
  };
  return (
    <form onSubmit={(e) => { e.preventDefault(); save(); }}>
      <label>Walk time<input value={walk} onChange={(e) => setWalk(e.target.value)} /></label>
      {canOverride(s) && <label>Max green override<input value={maxGreen} onChange={(e) => setMaxGreen(e.target.value)} /></label>}
      {error && <p role="alert">{error}</p>}
      <button type="submit">Save timing</button>
    </form>
  );
}
