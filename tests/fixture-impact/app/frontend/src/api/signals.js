import { request } from './http';

export const getSignals = () => request('signals');
export const getSchedule = () => request('schedule');
export const getAudit = () => request('audit');
