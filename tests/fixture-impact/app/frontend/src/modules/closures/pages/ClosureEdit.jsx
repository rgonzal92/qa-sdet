import { useState } from 'react';
import { saveClosure } from '../api/closures';

export function ClosureEdit({ item: start }) {
  const [item, setItem] = useState(start || {});
  const [error, setError] = useState('');
  const save = () => (!item.id ? setError('Check the road') : saveClosure(item).then(() => setError('')));
  return (
    <form aria-label="Edit closure" onSubmit={e => { e.preventDefault(); save(); }}>
      <label>Road <input name="road" value={item.road || ""} onChange={e => setItem({ ...item, road: e.target.value })} /></label><label>From <input name="from" value={item.from || ""} onChange={e => setItem({ ...item, from: e.target.value })} /></label><label>To <input name="to" value={item.to || ""} onChange={e => setItem({ ...item, to: e.target.value })} /></label><label>Kind <input name="kind" value={item.kind || ""} onChange={e => setItem({ ...item, kind: e.target.value })} /></label>
      <p role="alert">{error}</p>
      <button>Save</button>
    </form>
  );
}
