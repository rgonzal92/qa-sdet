import { useState } from 'react';
import { DataTable, EmptyState } from '../../../components';
import { useDetectors } from '../hooks/useDetectors';
import { useDetectorFormat } from '../utils/detectorFormat';
import { DetectorFilters } from '../components/DetectorFilters';

export function DetectorList() {
  const [filters, setFilters] = useState({});
  const rows = useDetectors(filters);
  const format = useDetectorFormat();
  return (
    <main>
      <h1>Detectors</h1>
      <DetectorFilters value={filters} onChange={setFilters} />
      {rows.length ? <DataTable label="Detectors" head={['Id', 'Lane', 'Occupancy']} rows={rows.map(format)} /> : <EmptyState text="No detectors" />}
    </main>
  );
}
