import { useEffect, useState } from 'react';
import { listAlerts } from '../api/alerts';

export function useAlerts(filters) {
  const [rows, setRows] = useState([]);
  useEffect(() => { listAlerts().then(all => setRows(all.filter(r => matchesFilters(r, filters)))); }, [filters]);
  return rows;
}

const matchesFilters = (row, filters) => Object.entries(filters || {}).every(([k, v]) => !v || String(row[k]).includes(v));
