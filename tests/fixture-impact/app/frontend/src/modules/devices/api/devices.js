import { request } from '../../../api/http';

export const listDevices = () => request('devices');
export const getDevice = id => request(`devices/${id}`);
export const saveDevice = item => request(`devices/${item.id || ''}`, { method: 'PUT', body: JSON.stringify(item) });
