import { useState } from 'react';
import { saveViolation } from '../api/violations';
import { matches } from '../../../validation/patterns';

export function ViolationEdit({ item: start }) {
  const [item, setItem] = useState(start || {});
  const [error, setError] = useState('');
  const save = () => (!matches('plate', item.plate) ? setError('Check the plate') : saveViolation(item).then(() => setError('')));
  return (
    <form aria-label="Edit violation" onSubmit={e => { e.preventDefault(); save(); }}>
      <label>Plate <input name="plate" value={item.plate || ""} onChange={e => setItem({ ...item, plate: e.target.value })} /></label><label>Zone <input name="zone" value={item.zone || ""} onChange={e => setItem({ ...item, zone: e.target.value })} /></label><label>Fine <input name="fine" value={item.fine || ""} onChange={e => setItem({ ...item, fine: e.target.value })} /></label>
      <p role="alert">{error}</p>
      <button>Save</button>
    </form>
  );
}
