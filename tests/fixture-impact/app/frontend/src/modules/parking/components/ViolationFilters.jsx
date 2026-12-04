export function ViolationFilters({ value, onChange }) {
  return (
    <form role="search" aria-label="Filter parking violations">
      <label>Plate <input name="plate" value={value.plate || ""} onChange={e => onChange({ ...value, plate: e.target.value })} /></label><label>Zone <input name="zone" value={value.zone || ""} onChange={e => onChange({ ...value, zone: e.target.value })} /></label>
    </form>
  );
}
