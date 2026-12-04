export function UserFilters({ value, onChange }) {
  return (
    <form role="search" aria-label="Filter users">
      <label>Name <input name="name" value={value.name || ""} onChange={e => onChange({ ...value, name: e.target.value })} /></label><label>Email <input name="email" value={value.email || ""} onChange={e => onChange({ ...value, email: e.target.value })} /></label>
    </form>
  );
}
