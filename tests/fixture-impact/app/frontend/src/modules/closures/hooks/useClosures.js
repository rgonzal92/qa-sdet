import { useEffect, useState } from 'react';
import { listClosures } from '../api/closures';

export function useClosures(filters) {
  const [rows, setRows] = useState([]);
  useEffect(() => { listClosures().then(all => setRows(all.filter(r => matchesFilters(r, filters)))); }, [filters]);
  return rows;
}

const matchesFilters = (row, filters) => Object.entries(filters || {}).every(([k, v]) => !v || String(row[k]).includes(v));
