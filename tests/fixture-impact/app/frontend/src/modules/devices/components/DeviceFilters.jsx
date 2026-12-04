export function DeviceFilters({ value, onChange }) {
  return (
    <form role="search" aria-label="Filter devices">
      <label>Id <input name="id" value={value.id || ""} onChange={e => onChange({ ...value, id: e.target.value })} /></label><label>Model <input name="model" value={value.model || ""} onChange={e => onChange({ ...value, model: e.target.value })} /></label>
    </form>
  );
}
