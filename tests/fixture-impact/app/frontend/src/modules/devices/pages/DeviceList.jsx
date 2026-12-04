import { useState } from 'react';
import { DataTable, EmptyState } from '../../../components';
import { useDevices } from '../hooks/useDevices';
import { useDeviceFormat } from '../utils/deviceFormat';
import { DeviceFilters } from '../components/DeviceFilters';

export function DeviceList() {
  const [filters, setFilters] = useState({});
  const rows = useDevices(filters);
  const format = useDeviceFormat();
  return (
    <main>
      <h1>Devices</h1>
      <DeviceFilters value={filters} onChange={setFilters} />
      {rows.length ? <DataTable label="Devices" head={['Id', 'Model', 'Firmware']} rows={rows.map(format)} /> : <EmptyState text="No devices" />}
    </main>
  );
}
