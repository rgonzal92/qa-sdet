import { useState } from 'react';
import { savePermit } from '../api/permits';
import { matches } from '../../../validation/patterns';

export function PermitEdit({ item: start }) {
  const [item, setItem] = useState(start || {});
  const [error, setError] = useState('');
  const save = () => (!matches('phone', item.number) ? setError('Check the number') : savePermit(item).then(() => setError('')));
  return (
    <form aria-label="Edit permit" onSubmit={e => { e.preventDefault(); save(); }}>
      <label>Number <input name="number" value={item.number || ""} onChange={e => setItem({ ...item, number: e.target.value })} /></label><label>Applicant <input name="applicant" value={item.applicant || ""} onChange={e => setItem({ ...item, applicant: e.target.value })} /></label><label>Phone <input name="phone" value={item.phone || ""} onChange={e => setItem({ ...item, phone: e.target.value })} /></label>
      <p role="alert">{error}</p>
      <button>Save</button>
    </form>
  );
}
