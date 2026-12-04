export function ClosureFilters({ value, onChange }) {
  return (
    <form role="search" aria-label="Filter closures">
      <label>Road <input name="road" value={value.road || ""} onChange={e => onChange({ ...value, road: e.target.value })} /></label><label>From <input name="from" value={value.from || ""} onChange={e => onChange({ ...value, from: e.target.value })} /></label>
    </form>
  );
}
