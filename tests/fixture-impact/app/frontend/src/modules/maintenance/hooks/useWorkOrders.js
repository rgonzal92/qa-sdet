import { useEffect, useState } from 'react';
import { listWorkOrders } from '../api/workOrders';

export function useWorkOrders(filters) {
  const [rows, setRows] = useState([]);
  useEffect(() => { listWorkOrders().then(all => setRows(all.filter(r => matchesFilters(r, filters)))); }, [filters]);
  return rows;
}

const matchesFilters = (row, filters) => Object.entries(filters || {}).every(([k, v]) => !v || String(row[k]).includes(v));
