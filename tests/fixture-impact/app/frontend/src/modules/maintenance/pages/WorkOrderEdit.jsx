import { useState } from 'react';
import { saveWorkOrder } from '../api/workOrders';
import { matches } from '../../../validation/patterns';

export function WorkOrderEdit({ item: start }) {
  const [item, setItem] = useState(start || {});
  const [error, setError] = useState('');
  const save = () => (!matches('intersectionId', item.id) ? setError('Check the id') : saveWorkOrder(item).then(() => setError('')));
  return (
    <form aria-label="Edit workorder" onSubmit={e => { e.preventDefault(); save(); }}>
      <label>Id <input name="id" value={item.id || ""} onChange={e => setItem({ ...item, id: e.target.value })} /></label><label>Asset <input name="asset" value={item.asset || ""} onChange={e => setItem({ ...item, asset: e.target.value })} /></label><label>Due <input name="due" value={item.due || ""} onChange={e => setItem({ ...item, due: e.target.value })} /></label>
      <p role="alert">{error}</p>
      <button>Save</button>
    </form>
  );
}
