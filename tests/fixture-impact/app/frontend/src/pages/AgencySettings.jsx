import { useState } from 'react';
import { saveAgencySettings } from '../api/agencySettings';
import { currentSettings } from '../state/settingsStore';
import { LABEL_CHOICES } from '../constants/labels';
import { currentRole } from '../state/session';

export function AgencySettings() {
  const [label, setLabel] = useState(currentSettings().patternLabel);
  const [msg, setMsg] = useState('');
  const admin = currentRole() === 'admin';
  const save = () =>
    saveAgencySettings({ patternLabel: label }).then(r => setMsg(r.error || 'Saved'));
  return (
    <main>
      <label>
        Pattern label
        <select id="label" value={label} disabled={!admin} onChange={e => setLabel(e.target.value)}>
          {LABEL_CHOICES.map(c => <option key={c}>{c}</option>)}
        </select>
      </label>
      <span id="preview">Example: {label} 3</span>
      <button id="save" disabled={!admin} onClick={save}>Save</button>
      <p id="msg" role="status">{msg}</p>
    </main>
  );
}
