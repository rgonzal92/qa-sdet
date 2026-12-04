import { useEffect, useState } from 'react';
import { listSignMessages } from '../api/signMessages';

export function useSignMessages(filters) {
  const [rows, setRows] = useState([]);
  useEffect(() => { listSignMessages().then(all => setRows(all.filter(r => matchesFilters(r, filters)))); }, [filters]);
  return rows;
}

const matchesFilters = (row, filters) => Object.entries(filters || {}).every(([k, v]) => !v || String(row[k]).includes(v));
