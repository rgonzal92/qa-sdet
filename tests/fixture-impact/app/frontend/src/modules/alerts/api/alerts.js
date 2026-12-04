import { request } from '../../../api/http';

export const listAlerts = () => request('alerts');
export const getAlert = id => request(`alerts/${id}`);
export const saveAlert = item => request(`alerts/${item.id || ''}`, { method: 'PUT', body: JSON.stringify(item) });
