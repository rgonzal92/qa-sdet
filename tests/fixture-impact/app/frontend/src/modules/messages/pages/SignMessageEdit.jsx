import { useState } from 'react';
import { saveSignMessage } from '../api/signMessages';

export function SignMessageEdit({ item: start }) {
  const [item, setItem] = useState(start || {});
  const [error, setError] = useState('');
  const save = () => (!item.id ? setError('Check the sign') : saveSignMessage(item).then(() => setError('')));
  return (
    <form aria-label="Edit signmessage" onSubmit={e => { e.preventDefault(); save(); }}>
      <label>Sign <input name="sign" value={item.sign || ""} onChange={e => setItem({ ...item, sign: e.target.value })} /></label><label>Text <input name="text" value={item.text || ""} onChange={e => setItem({ ...item, text: e.target.value })} /></label><label>Until <input name="until" value={item.until || ""} onChange={e => setItem({ ...item, until: e.target.value })} /></label>
      <p role="alert">{error}</p>
      <button>Save</button>
    </form>
  );
}
