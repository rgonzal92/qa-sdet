import { request } from '../../../api/http';

export const listPrioritys = () => request('transit');
export const getPriority = id => request(`transit/${id}`);
export const savePriority = item => request(`transit/${item.id || ''}`, { method: 'PUT', body: JSON.stringify(item) });
