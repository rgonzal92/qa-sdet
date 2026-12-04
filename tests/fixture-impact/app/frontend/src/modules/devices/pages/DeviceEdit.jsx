import { useState } from 'react';
import { saveDevice } from '../api/devices';

export function DeviceEdit({ item: start }) {
  const [item, setItem] = useState(start || {});
  const [error, setError] = useState('');
  const save = () => (!item.id ? setError('Check the id') : saveDevice(item).then(() => setError('')));
  return (
    <form aria-label="Edit device" onSubmit={e => { e.preventDefault(); save(); }}>
      <label>Id <input name="id" value={item.id || ""} onChange={e => setItem({ ...item, id: e.target.value })} /></label><label>Model <input name="model" value={item.model || ""} onChange={e => setItem({ ...item, model: e.target.value })} /></label><label>Firmware <input name="firmware" value={item.firmware || ""} onChange={e => setItem({ ...item, firmware: e.target.value })} /></label>
      <p role="alert">{error}</p>
      <button>Save</button>
    </form>
  );
}
