import { useState } from 'react';
import { DataTable, EmptyState } from '../../../components';
import { useUsers } from '../hooks/useUsers';
import { useUserFormat } from '../utils/userFormat';
import { UserFilters } from '../components/UserFilters';

export function UserList() {
  const [filters, setFilters] = useState({});
  const rows = useUsers(filters);
  const format = useUserFormat();
  return (
    <main>
      <h1>Users</h1>
      <UserFilters value={filters} onChange={setFilters} />
      {rows.length ? <DataTable label="Users" head={['Name', 'Email', 'Role']} rows={rows.map(format)} /> : <EmptyState text="No users" />}
    </main>
  );
}
