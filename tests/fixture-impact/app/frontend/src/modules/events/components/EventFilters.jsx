export function EventFilters({ value, onChange }) {
  return (
    <form role="search" aria-label="Filter events">
      <label>Name <input name="name" value={value.name || ""} onChange={e => onChange({ ...value, name: e.target.value })} /></label><label>Venue <input name="venue" value={value.venue || ""} onChange={e => onChange({ ...value, venue: e.target.value })} /></label>
    </form>
  );
}
