import { request } from '../../../api/http';

export const listCameras = () => request('cameras');
export const getCamera = id => request(`cameras/${id}`);
export const saveCamera = item => request(`cameras/${item.id || ''}`, { method: 'PUT', body: JSON.stringify(item) });
