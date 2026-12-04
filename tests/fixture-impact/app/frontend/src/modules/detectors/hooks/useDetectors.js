import { useEffect, useState } from 'react';
import { listDetectors } from '../api/detectors';

export function useDetectors(filters) {
  const [rows, setRows] = useState([]);
  useEffect(() => { listDetectors().then(all => setRows(all.filter(r => matchesFilters(r, filters)))); }, [filters]);
  return rows;
}

const matchesFilters = (row, filters) => Object.entries(filters || {}).every(([k, v]) => !v || String(row[k]).includes(v));
