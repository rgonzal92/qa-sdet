import { useState } from 'react';
import { DataTable, EmptyState } from '../../../components';
import { useCameras } from '../hooks/useCameras';
import { useCameraFormat } from '../utils/cameraFormat';
import { CameraFilters } from '../components/CameraFilters';

export function CameraList() {
  const [filters, setFilters] = useState({});
  const rows = useCameras(filters);
  const format = useCameraFormat();
  return (
    <main>
      <h1>Cameras</h1>
      <CameraFilters value={filters} onChange={setFilters} />
      {rows.length ? <DataTable label="Cameras" head={['Id', 'Location', 'Status']} rows={rows.map(format)} /> : <EmptyState text="No cameras" />}
    </main>
  );
}
