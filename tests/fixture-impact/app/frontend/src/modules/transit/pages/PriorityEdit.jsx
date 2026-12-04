import { useState } from 'react';
import { savePriority } from '../api/prioritys';
import { matches } from '../../../validation/patterns';

export function PriorityEdit({ item: start }) {
  const [item, setItem] = useState(start || {});
  const [error, setError] = useState('');
  const save = () => (!matches('intersectionId', item.route) ? setError('Check the route') : savePriority(item).then(() => setError('')));
  return (
    <form aria-label="Edit priority" onSubmit={e => { e.preventDefault(); save(); }}>
      <label>Route <input name="route" value={item.route || ""} onChange={e => setItem({ ...item, route: e.target.value })} /></label><label>Intersection <input name="intersection" value={item.intersection || ""} onChange={e => setItem({ ...item, intersection: e.target.value })} /></label><label>Granted <input name="granted" value={item.granted || ""} onChange={e => setItem({ ...item, granted: e.target.value })} /></label>
      <p role="alert">{error}</p>
      <button>Save</button>
    </form>
  );
}
