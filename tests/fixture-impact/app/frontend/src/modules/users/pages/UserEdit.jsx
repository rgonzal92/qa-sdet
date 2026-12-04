import { useState } from 'react';
import { saveUser } from '../api/users';
import { matches } from '../../../validation/patterns';

export function UserEdit({ item: start }) {
  const [item, setItem] = useState(start || {});
  const [error, setError] = useState('');
  const save = () => (!matches('email', item.name) ? setError('Check the name') : saveUser(item).then(() => setError('')));
  return (
    <form aria-label="Edit user" onSubmit={e => { e.preventDefault(); save(); }}>
      <label>Name <input name="name" value={item.name || ""} onChange={e => setItem({ ...item, name: e.target.value })} /></label><label>Email <input name="email" value={item.email || ""} onChange={e => setItem({ ...item, email: e.target.value })} /></label><label>Role <input name="role" value={item.role || ""} onChange={e => setItem({ ...item, role: e.target.value })} /></label>
      <p role="alert">{error}</p>
      <button>Save</button>
    </form>
  );
}
