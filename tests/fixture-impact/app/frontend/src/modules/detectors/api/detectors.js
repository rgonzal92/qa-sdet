import { request } from '../../../api/http';

export const listDetectors = () => request('detectors');
export const getDetector = id => request(`detectors/${id}`);
export const saveDetector = item => request(`detectors/${item.id || ''}`, { method: 'PUT', body: JSON.stringify(item) });
