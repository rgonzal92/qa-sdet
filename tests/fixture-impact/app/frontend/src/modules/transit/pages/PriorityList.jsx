import { useState } from 'react';
import { DataTable, EmptyState } from '../../../components';
import { usePrioritys } from '../hooks/usePrioritys';
import { usePriorityFormat } from '../utils/priorityFormat';
import { PriorityFilters } from '../components/PriorityFilters';

export function PriorityList() {
  const [filters, setFilters] = useState({});
  const rows = usePrioritys(filters);
  const format = usePriorityFormat();
  return (
    <main>
      <h1>Transit priority</h1>
      <PriorityFilters value={filters} onChange={setFilters} />
      {rows.length ? <DataTable label="Transit priority" head={['Route', 'Intersection', 'Granted']} rows={rows.map(format)} /> : <EmptyState text="No transit priority" />}
    </main>
  );
}
