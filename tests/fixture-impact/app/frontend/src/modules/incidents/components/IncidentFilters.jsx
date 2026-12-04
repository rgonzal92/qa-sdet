export function IncidentFilters({ value, onChange }) {
  return (
    <form role="search" aria-label="Filter incidents">
      <label>Id <input name="id" value={value.id || ""} onChange={e => onChange({ ...value, id: e.target.value })} /></label><label>Road <input name="road" value={value.road || ""} onChange={e => onChange({ ...value, road: e.target.value })} /></label>
    </form>
  );
}
