import { useState } from 'react';
import { DataTable, EmptyState } from '../../../components';
import { useAlerts } from '../hooks/useAlerts';
import { useAlertFormat } from '../utils/alertFormat';
import { AlertFilters } from '../components/AlertFilters';

export function AlertList() {
  const [filters, setFilters] = useState({});
  const rows = useAlerts(filters);
  const format = useAlertFormat();
  return (
    <main>
      <h1>Alerts</h1>
      <AlertFilters value={filters} onChange={setFilters} />
      {rows.length ? <DataTable label="Alerts" head={['When', 'Severity', 'Message']} rows={rows.map(format)} /> : <EmptyState text="No alerts" />}
    </main>
  );
}
