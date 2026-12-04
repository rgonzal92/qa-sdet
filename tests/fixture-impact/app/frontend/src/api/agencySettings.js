import { request } from './http';

export const getAgencySettings = () => request('agency-settings');
export const saveAgencySettings = settings =>
  request('agency-settings', { method: 'PUT', body: JSON.stringify(settings) });
