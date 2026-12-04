export function SignMessageFilters({ value, onChange }) {
  return (
    <form role="search" aria-label="Filter sign messages">
      <label>Sign <input name="sign" value={value.sign || ""} onChange={e => onChange({ ...value, sign: e.target.value })} /></label><label>Text <input name="text" value={value.text || ""} onChange={e => onChange({ ...value, text: e.target.value })} /></label>
    </form>
  );
}
