import { useState } from 'react';
import { DataTable, EmptyState } from '../../../components';
import { useIncidents } from '../hooks/useIncidents';
import { useIncidentFormat } from '../utils/incidentFormat';
import { IncidentFilters } from '../components/IncidentFilters';

export function IncidentList() {
  const [filters, setFilters] = useState({});
  const rows = useIncidents(filters);
  const format = useIncidentFormat();
  return (
    <main>
      <h1>Incidents</h1>
      <IncidentFilters value={filters} onChange={setFilters} />
      {rows.length ? <DataTable label="Incidents" head={['Id', 'Road', 'Type', 'Reported']} rows={rows.map(format)} /> : <EmptyState text="No incidents" />}
    </main>
  );
}
