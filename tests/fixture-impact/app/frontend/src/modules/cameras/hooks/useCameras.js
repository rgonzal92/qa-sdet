import { useEffect, useState } from 'react';
import { listCameras } from '../api/cameras';

export function useCameras(filters) {
  const [rows, setRows] = useState([]);
  useEffect(() => { listCameras().then(all => setRows(all.filter(r => matchesFilters(r, filters)))); }, [filters]);
  return rows;
}

const matchesFilters = (row, filters) => Object.entries(filters || {}).every(([k, v]) => !v || String(row[k]).includes(v));
