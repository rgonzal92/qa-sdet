import { request } from '../../../api/http';

export const listClosures = () => request('closures');
export const getClosure = id => request(`closures/${id}`);
export const saveClosure = item => request(`closures/${item.id || ''}`, { method: 'PUT', body: JSON.stringify(item) });
