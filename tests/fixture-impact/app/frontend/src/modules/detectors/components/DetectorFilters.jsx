export function DetectorFilters({ value, onChange }) {
  return (
    <form role="search" aria-label="Filter detectors">
      <label>Id <input name="id" value={value.id || ""} onChange={e => onChange({ ...value, id: e.target.value })} /></label><label>Lane <input name="lane" value={value.lane || ""} onChange={e => onChange({ ...value, lane: e.target.value })} /></label>
    </form>
  );
}
