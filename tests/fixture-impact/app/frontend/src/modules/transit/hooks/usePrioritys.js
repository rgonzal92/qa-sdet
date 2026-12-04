import { useEffect, useState } from 'react';
import { listPrioritys } from '../api/prioritys';

export function usePrioritys(filters) {
  const [rows, setRows] = useState([]);
  useEffect(() => { listPrioritys().then(all => setRows(all.filter(r => matchesFilters(r, filters)))); }, [filters]);
  return rows;
}

const matchesFilters = (row, filters) => Object.entries(filters || {}).every(([k, v]) => !v || String(row[k]).includes(v));
