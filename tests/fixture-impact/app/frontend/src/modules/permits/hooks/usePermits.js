import { useEffect, useState } from 'react';
import { listPermits } from '../api/permits';

export function usePermits(filters) {
  const [rows, setRows] = useState([]);
  useEffect(() => { listPermits().then(all => setRows(all.filter(r => matchesFilters(r, filters)))); }, [filters]);
  return rows;
}

const matchesFilters = (row, filters) => Object.entries(filters || {}).every(([k, v]) => !v || String(row[k]).includes(v));
