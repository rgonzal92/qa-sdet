import { useState } from 'react';
import { sendCommand } from '../api/commands';

// Commands for one device. Run program sends the device a program by its number, at once.
export function CommandDialog({ deviceId }: { deviceId: string }) {
  const [program, setProgram] = useState('1');
  const [result, setResult] = useState('');
  const run = () =>
    sendCommand(deviceId, { command: 'run-program', program: Number(program) })
      .then(() => setResult(`Program ${program} is running`))
      .catch((e) => setResult(e.message));
  return (
    <dialog open>
      <h2>Commands</h2>
      <label>Program number (1 to 16)<input value={program} onChange={(e) => setProgram(e.target.value)} /></label>
      <button onClick={run}>Run program</button>
      <p role="status">{result}</p>
    </dialog>
  );
}
