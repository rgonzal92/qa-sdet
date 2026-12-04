import { useState } from 'react';
import { saveAlert } from '../api/alerts';

export function AlertEdit({ item: start }) {
  const [item, setItem] = useState(start || {});
  const [error, setError] = useState('');
  const save = () => (!item.id ? setError('Check the when') : saveAlert(item).then(() => setError('')));
  return (
    <form aria-label="Edit alert" onSubmit={e => { e.preventDefault(); save(); }}>
      <label>When <input name="when" value={item.when || ""} onChange={e => setItem({ ...item, when: e.target.value })} /></label><label>Severity <input name="severity" value={item.severity || ""} onChange={e => setItem({ ...item, severity: e.target.value })} /></label><label>Message <input name="message" value={item.message || ""} onChange={e => setItem({ ...item, message: e.target.value })} /></label>
      <p role="alert">{error}</p>
      <button>Save</button>
    </form>
  );
}
