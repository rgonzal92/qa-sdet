export function AlertFilters({ value, onChange }) {
  return (
    <form role="search" aria-label="Filter alerts">
      <label>When <input name="when" value={value.when || ""} onChange={e => onChange({ ...value, when: e.target.value })} /></label><label>Severity <input name="severity" value={value.severity || ""} onChange={e => onChange({ ...value, severity: e.target.value })} /></label>
    </form>
  );
}
