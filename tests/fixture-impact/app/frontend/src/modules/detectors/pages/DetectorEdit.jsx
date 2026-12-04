import { useState } from 'react';
import { saveDetector } from '../api/detectors';

export function DetectorEdit({ item: start }) {
  const [item, setItem] = useState(start || {});
  const [error, setError] = useState('');
  const save = () => (!item.id ? setError('Check the id') : saveDetector(item).then(() => setError('')));
  return (
    <form aria-label="Edit detector" onSubmit={e => { e.preventDefault(); save(); }}>
      <label>Id <input name="id" value={item.id || ""} onChange={e => setItem({ ...item, id: e.target.value })} /></label><label>Lane <input name="lane" value={item.lane || ""} onChange={e => setItem({ ...item, lane: e.target.value })} /></label><label>Occupancy <input name="occupancy" value={item.occupancy || ""} onChange={e => setItem({ ...item, occupancy: e.target.value })} /></label>
      <p role="alert">{error}</p>
      <button>Save</button>
    </form>
  );
}
