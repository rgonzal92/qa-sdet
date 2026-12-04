import { useState } from 'react';
import { DataTable, EmptyState } from '../../../components';
import { useViolations } from '../hooks/useViolations';
import { useViolationFormat } from '../utils/violationFormat';
import { ViolationFilters } from '../components/ViolationFilters';

export function ViolationList() {
  const [filters, setFilters] = useState({});
  const rows = useViolations(filters);
  const format = useViolationFormat();
  return (
    <main>
      <h1>Parking violations</h1>
      <ViolationFilters value={filters} onChange={setFilters} />
      {rows.length ? <DataTable label="Parking violations" head={['Plate', 'Zone', 'Fine']} rows={rows.map(format)} /> : <EmptyState text="No parking violations" />}
    </main>
  );
}
