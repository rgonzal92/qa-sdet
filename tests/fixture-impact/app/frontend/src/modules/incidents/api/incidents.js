import { request } from '../../../api/http';

export const listIncidents = () => request('incidents');
export const getIncident = id => request(`incidents/${id}`);
export const saveIncident = item => request(`incidents/${item.id || ''}`, { method: 'PUT', body: JSON.stringify(item) });
