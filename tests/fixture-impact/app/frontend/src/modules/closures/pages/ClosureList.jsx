import { useState } from 'react';
import { DataTable, EmptyState } from '../../../components';
import { useClosures } from '../hooks/useClosures';
import { useClosureFormat } from '../utils/closureFormat';
import { ClosureFilters } from '../components/ClosureFilters';

export function ClosureList() {
  const [filters, setFilters] = useState({});
  const rows = useClosures(filters);
  const format = useClosureFormat();
  return (
    <main>
      <h1>Closures</h1>
      <ClosureFilters value={filters} onChange={setFilters} />
      {rows.length ? <DataTable label="Closures" head={['Road', 'From', 'To', 'Kind']} rows={rows.map(format)} /> : <EmptyState text="No closures" />}
    </main>
  );
}
