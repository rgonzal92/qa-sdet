import { useState } from 'react';
import { getSignals } from '../api/signals';
import { PatternSelect, RunningBadge } from '../components';

export function IntersectionDetail() {
  const id = new URLSearchParams(location.search).get('id') || 'I-101';
  const signal = getSignals().find(s => s.id === id);
  const [open, setOpen] = useState(false);
  const [pick, setPick] = useState(signal.pattern);
  return (
    <main>
      <h2>{signal.name} <RunningBadge pattern={signal.pattern} /></h2>
      <button onClick={() => setOpen(true)}>Change pattern</button>
      {open && (
        <dialog open aria-label="Change pattern">
          <PatternSelect value={pick} onChange={setPick} />
          <button onClick={() => setOpen(false)}>Close</button>
        </dialog>
      )}
    </main>
  );
}
