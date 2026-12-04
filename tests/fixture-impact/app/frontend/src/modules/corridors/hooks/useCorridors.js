import { useEffect, useState } from 'react';
import { listCorridors } from '../api/corridors';

export function useCorridors(filters) {
  const [rows, setRows] = useState([]);
  useEffect(() => { listCorridors().then(all => setRows(all.filter(r => matchesFilters(r, filters)))); }, [filters]);
  return rows;
}

const matchesFilters = (row, filters) => Object.entries(filters || {}).every(([k, v]) => !v || String(row[k]).includes(v));
