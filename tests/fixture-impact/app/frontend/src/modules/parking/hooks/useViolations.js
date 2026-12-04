import { useEffect, useState } from 'react';
import { listViolations } from '../api/violations';

export function useViolations(filters) {
  const [rows, setRows] = useState([]);
  useEffect(() => { listViolations().then(all => setRows(all.filter(r => matchesFilters(r, filters)))); }, [filters]);
  return rows;
}

const matchesFilters = (row, filters) => Object.entries(filters || {}).every(([k, v]) => !v || String(row[k]).includes(v));
