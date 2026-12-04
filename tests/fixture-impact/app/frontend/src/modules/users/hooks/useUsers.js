import { useEffect, useState } from 'react';
import { listUsers } from '../api/users';

export function useUsers(filters) {
  const [rows, setRows] = useState([]);
  useEffect(() => { listUsers().then(all => setRows(all.filter(r => matchesFilters(r, filters)))); }, [filters]);
  return rows;
}

const matchesFilters = (row, filters) => Object.entries(filters || {}).every(([k, v]) => !v || String(row[k]).includes(v));
