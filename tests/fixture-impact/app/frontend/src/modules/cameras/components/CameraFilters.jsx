export function CameraFilters({ value, onChange }) {
  return (
    <form role="search" aria-label="Filter cameras">
      <label>Id <input name="id" value={value.id || ""} onChange={e => onChange({ ...value, id: e.target.value })} /></label><label>Location <input name="location" value={value.location || ""} onChange={e => onChange({ ...value, location: e.target.value })} /></label>
    </form>
  );
}
