import { useState } from 'react';
import { useMutation } from '@apollo/client';
import { SAVE_ZONE } from '../api/zones';
import { validateSpeed } from '../validation';

// New zone: name and speed limit; Save checks the limit before it sends.
export default function ZoneForm() {
  const [name, setName] = useState('');
  const [speed, setSpeed] = useState('');
  const [error, setError] = useState<string | null>(null);
  const [save] = useMutation(SAVE_ZONE);
  const submit = () => {
    const problem = validateSpeed(speed);
    setError(problem);
    if (!problem) save({ variables: { input: { name, speed: Number(speed) } } });
  };
  return (
    <form onSubmit={(e) => { e.preventDefault(); submit(); }}>
      <label>Zone name<input value={name} onChange={(e) => setName(e.target.value)} /></label>
      <label>Speed limit<input value={speed} onChange={(e) => setSpeed(e.target.value)} /></label>
      {error && <p role="alert">{error}</p>}
      <button type="submit">Save</button>
    </form>
  );
}
