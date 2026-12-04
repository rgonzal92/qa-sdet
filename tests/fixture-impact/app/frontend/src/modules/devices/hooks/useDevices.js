import { useEffect, useState } from 'react';
import { listDevices } from '../api/devices';

export function useDevices(filters) {
  const [rows, setRows] = useState([]);
  useEffect(() => { listDevices().then(all => setRows(all.filter(r => matchesFilters(r, filters)))); }, [filters]);
  return rows;
}

const matchesFilters = (row, filters) => Object.entries(filters || {}).every(([k, v]) => !v || String(row[k]).includes(v));
