import { request } from '../../../api/http';

export const listUsers = () => request('users');
export const getUser = id => request(`users/${id}`);
export const saveUser = item => request(`users/${item.id || ''}`, { method: 'PUT', body: JSON.stringify(item) });
