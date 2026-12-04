import { useEffect, useState } from 'react';
import { listEvents } from '../api/events';

export function useEvents(filters) {
  const [rows, setRows] = useState([]);
  useEffect(() => { listEvents().then(all => setRows(all.filter(r => matchesFilters(r, filters)))); }, [filters]);
  return rows;
}

const matchesFilters = (row, filters) => Object.entries(filters || {}).every(([k, v]) => !v || String(row[k]).includes(v));
