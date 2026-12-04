export function WorkOrderFilters({ value, onChange }) {
  return (
    <form role="search" aria-label="Filter work orders">
      <label>Id <input name="id" value={value.id || ""} onChange={e => onChange({ ...value, id: e.target.value })} /></label><label>Asset <input name="asset" value={value.asset || ""} onChange={e => onChange({ ...value, asset: e.target.value })} /></label>
    </form>
  );
}
