import { request } from '../../../api/http';

export const listSignMessages = () => request('messages');
export const getSignMessage = id => request(`messages/${id}`);
export const saveSignMessage = item => request(`messages/${item.id || ''}`, { method: 'PUT', body: JSON.stringify(item) });
