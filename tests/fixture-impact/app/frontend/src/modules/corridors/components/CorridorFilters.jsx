export function CorridorFilters({ value, onChange }) {
  return (
    <form role="search" aria-label="Filter corridors">
      <label>Name <input name="name" value={value.name || ""} onChange={e => onChange({ ...value, name: e.target.value })} /></label><label>Length <input name="length" value={value.length || ""} onChange={e => onChange({ ...value, length: e.target.value })} /></label>
    </form>
  );
}
