export type ScheduleEntry = { time: string; programNumber: number; cycleLength: number };

export const loadSchedule = (deviceId: string): Promise<ScheduleEntry[]> =>
  fetch(`/api/devices/${deviceId}/schedule`).then((r) => r.json());
