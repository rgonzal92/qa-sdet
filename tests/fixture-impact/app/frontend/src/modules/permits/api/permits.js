import { request } from '../../../api/http';

export const listPermits = () => request('permits');
export const getPermit = id => request(`permits/${id}`);
export const savePermit = item => request(`permits/${item.id || ''}`, { method: 'PUT', body: JSON.stringify(item) });
