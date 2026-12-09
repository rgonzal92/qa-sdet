import { useState } from 'react';
import { loadPrograms, saveProgram } from '../api/programs';

// A device's programs, 1 to 16: each row has a cycle length in seconds. 0 means the program is not set.
export function ProgramTable({ deviceId }: { deviceId: string }) {
  const [rows, setRows] = useState(() => loadPrograms(deviceId));
  const [error, setError] = useState('');
  const save = (number: number, cycleLength: number) => {
    if (!Number.isInteger(cycleLength) || cycleLength < 0 || cycleLength > 255) {
      setError('Cycle length must be 0 to 255 seconds');
      return;
    }
    saveProgram(deviceId, number, cycleLength).then(setRows);
  };
  return (
    <table>
      <caption>Programs {error && <span role="alert">{error}</span>}</caption>
      <tbody>
        {rows.map((r) => (
          <tr key={r.number}>
            <td>Program {r.number}</td>
            <td>{r.cycleLength === 0 ? 'Not set' : `${r.cycleLength} s`}</td>
            <td><input aria-label={`Cycle length of program ${r.number}`} defaultValue={r.cycleLength} onBlur={(e) => save(r.number, Number(e.target.value))} /></td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
