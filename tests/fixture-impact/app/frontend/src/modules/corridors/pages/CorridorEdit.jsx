import { useState } from 'react';
import { saveCorridor } from '../api/corridors';

export function CorridorEdit({ item: start }) {
  const [item, setItem] = useState(start || {});
  const [error, setError] = useState('');
  const save = () => (!item.id ? setError('Check the name') : saveCorridor(item).then(() => setError('')));
  return (
    <form aria-label="Edit corridor" onSubmit={e => { e.preventDefault(); save(); }}>
      <label>Name <input name="name" value={item.name || ""} onChange={e => setItem({ ...item, name: e.target.value })} /></label><label>Length <input name="length" value={item.length || ""} onChange={e => setItem({ ...item, length: e.target.value })} /></label><label>Signals <input name="signals" value={item.signals || ""} onChange={e => setItem({ ...item, signals: e.target.value })} /></label>
      <p role="alert">{error}</p>
      <button>Save</button>
    </form>
  );
}
