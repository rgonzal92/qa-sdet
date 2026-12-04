import { useState } from 'react';
import { DataTable, EmptyState } from '../../../components';
import { useWorkOrders } from '../hooks/useWorkOrders';
import { useWorkOrderFormat } from '../utils/workOrderFormat';
import { WorkOrderFilters } from '../components/WorkOrderFilters';

export function WorkOrderList() {
  const [filters, setFilters] = useState({});
  const rows = useWorkOrders(filters);
  const format = useWorkOrderFormat();
  return (
    <main>
      <h1>Work orders</h1>
      <WorkOrderFilters value={filters} onChange={setFilters} />
      {rows.length ? <DataTable label="Work orders" head={['Id', 'Asset', 'Due']} rows={rows.map(format)} /> : <EmptyState text="No work orders" />}
    </main>
  );
}
