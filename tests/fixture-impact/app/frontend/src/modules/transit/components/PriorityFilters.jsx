export function PriorityFilters({ value, onChange }) {
  return (
    <form role="search" aria-label="Filter transit priority">
      <label>Route <input name="route" value={value.route || ""} onChange={e => onChange({ ...value, route: e.target.value })} /></label><label>Intersection <input name="intersection" value={value.intersection || ""} onChange={e => onChange({ ...value, intersection: e.target.value })} /></label>
    </form>
  );
}
