import { request } from '../../../api/http';

export const listViolations = () => request('parking');
export const getViolation = id => request(`parking/${id}`);
export const saveViolation = item => request(`parking/${item.id || ''}`, { method: 'PUT', body: JSON.stringify(item) });
