import { request } from '../../../api/http';

export const listCorridors = () => request('corridors');
export const getCorridor = id => request(`corridors/${id}`);
export const saveCorridor = item => request(`corridors/${item.id || ''}`, { method: 'PUT', body: JSON.stringify(item) });
