import { useEffect, useState } from 'react';
import { request } from '../../../api/http';

export function useClosures() {
  const [rows, setRows] = useState([]);
  useEffect(() => { request('closures').then(setRows); }, []);
  return rows;
}
