import { useState } from 'react';
import { saveEvent } from '../api/events';

export function EventEdit({ item: start }) {
  const [item, setItem] = useState(start || {});
  const [error, setError] = useState('');
  const save = () => (!item.id ? setError('Check the name') : saveEvent(item).then(() => setError('')));
  return (
    <form aria-label="Edit event" onSubmit={e => { e.preventDefault(); save(); }}>
      <label>Name <input name="name" value={item.name || ""} onChange={e => setItem({ ...item, name: e.target.value })} /></label><label>Venue <input name="venue" value={item.venue || ""} onChange={e => setItem({ ...item, venue: e.target.value })} /></label><label>Starts <input name="starts" value={item.starts || ""} onChange={e => setItem({ ...item, starts: e.target.value })} /></label>
      <p role="alert">{error}</p>
      <button>Save</button>
    </form>
  );
}
