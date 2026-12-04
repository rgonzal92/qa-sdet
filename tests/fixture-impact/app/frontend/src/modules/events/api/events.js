import { request } from '../../../api/http';

export const listEvents = () => request('events');
export const getEvent = id => request(`events/${id}`);
export const saveEvent = item => request(`events/${item.id || ''}`, { method: 'PUT', body: JSON.stringify(item) });
