import { useEffect, useState } from 'react';
import { listIncidents } from '../api/incidents';

export function useIncidents(filters) {
  const [rows, setRows] = useState([]);
  useEffect(() => { listIncidents().then(all => setRows(all.filter(r => matchesFilters(r, filters)))); }, [filters]);
  return rows;
}

const matchesFilters = (row, filters) => Object.entries(filters || {}).every(([k, v]) => !v || String(row[k]).includes(v));
