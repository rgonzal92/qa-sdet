import { useState } from 'react';
import { DataTable, EmptyState } from '../../../components';
import { usePermits } from '../hooks/usePermits';
import { usePermitFormat } from '../utils/permitFormat';
import { PermitFilters } from '../components/PermitFilters';

export function PermitList() {
  const [filters, setFilters] = useState({});
  const rows = usePermits(filters);
  const format = usePermitFormat();
  return (
    <main>
      <h1>Permits</h1>
      <PermitFilters value={filters} onChange={setFilters} />
      {rows.length ? <DataTable label="Permits" head={['Number', 'Applicant', 'Phone']} rows={rows.map(format)} /> : <EmptyState text="No permits" />}
    </main>
  );
}
