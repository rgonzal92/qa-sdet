import { useState } from 'react';
import { DataTable, EmptyState } from '../../../components';
import { useCorridors } from '../hooks/useCorridors';
import { useCorridorFormat } from '../utils/corridorFormat';
import { CorridorFilters } from '../components/CorridorFilters';

export function CorridorList() {
  const [filters, setFilters] = useState({});
  const rows = useCorridors(filters);
  const format = useCorridorFormat();
  return (
    <main>
      <h1>Corridors</h1>
      <CorridorFilters value={filters} onChange={setFilters} />
      {rows.length ? <DataTable label="Corridors" head={['Name', 'Length', 'Signals']} rows={rows.map(format)} /> : <EmptyState text="No corridors" />}
    </main>
  );
}
