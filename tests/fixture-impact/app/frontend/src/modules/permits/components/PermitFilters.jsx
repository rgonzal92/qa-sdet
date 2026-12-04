export function PermitFilters({ value, onChange }) {
  return (
    <form role="search" aria-label="Filter permits">
      <label>Number <input name="number" value={value.number || ""} onChange={e => onChange({ ...value, number: e.target.value })} /></label><label>Applicant <input name="applicant" value={value.applicant || ""} onChange={e => onChange({ ...value, applicant: e.target.value })} /></label>
    </form>
  );
}
