import { request } from '../../../api/http';

export const listWorkOrders = () => request('maintenance');
export const getWorkOrder = id => request(`maintenance/${id}`);
export const saveWorkOrder = item => request(`maintenance/${item.id || ''}`, { method: 'PUT', body: JSON.stringify(item) });
