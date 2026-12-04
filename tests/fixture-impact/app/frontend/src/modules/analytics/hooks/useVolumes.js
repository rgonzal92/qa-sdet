import { useEffect, useState } from 'react';
import { request } from '../../../api/http';

export function useVolumes() {
  const [rows, setRows] = useState([]);
  useEffect(() => { request('analytics/volumes').then(setRows); }, []);
  return rows;
}
