import { useState } from 'react';
import { saveIncident } from '../api/incidents';

export function IncidentEdit({ item: start }) {
  const [item, setItem] = useState(start || {});
  const [error, setError] = useState('');
  const save = () => (!item.id ? setError('Check the id') : saveIncident(item).then(() => setError('')));
  return (
    <form aria-label="Edit incident" onSubmit={e => { e.preventDefault(); save(); }}>
      <label>Id <input name="id" value={item.id || ""} onChange={e => setItem({ ...item, id: e.target.value })} /></label><label>Road <input name="road" value={item.road || ""} onChange={e => setItem({ ...item, road: e.target.value })} /></label><label>Type <input name="type" value={item.type || ""} onChange={e => setItem({ ...item, type: e.target.value })} /></label><label>Reported <input name="reported" value={item.reported || ""} onChange={e => setItem({ ...item, reported: e.target.value })} /></label>
      <p role="alert">{error}</p>
      <button>Save</button>
    </form>
  );
}
