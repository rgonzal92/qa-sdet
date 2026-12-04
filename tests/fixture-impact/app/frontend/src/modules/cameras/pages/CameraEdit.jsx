import { useState } from 'react';
import { saveCamera } from '../api/cameras';
import { matches } from '../../../validation/patterns';

export function CameraEdit({ item: start }) {
  const [item, setItem] = useState(start || {});
  const [error, setError] = useState('');
  const save = () => (!matches('cameraId', item.id) ? setError('Check the id') : saveCamera(item).then(() => setError('')));
  return (
    <form aria-label="Edit camera" onSubmit={e => { e.preventDefault(); save(); }}>
      <label>Id <input name="id" value={item.id || ""} onChange={e => setItem({ ...item, id: e.target.value })} /></label><label>Location <input name="location" value={item.location || ""} onChange={e => setItem({ ...item, location: e.target.value })} /></label><label>Status <input name="status" value={item.status || ""} onChange={e => setItem({ ...item, status: e.target.value })} /></label>
      <p role="alert">{error}</p>
      <button>Save</button>
    </form>
  );
}
