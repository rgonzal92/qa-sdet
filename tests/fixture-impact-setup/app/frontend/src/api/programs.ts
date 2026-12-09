export type ProgramRow = { number: number; cycleLength: number };

export const loadPrograms = (deviceId: string): ProgramRow[] =>
  JSON.parse(sessionStorage.getItem(`programs-${deviceId}`) ?? '[]');

export const saveProgram = (deviceId: string, number: number, cycleLength: number): Promise<ProgramRow[]> =>
  fetch(`/api/devices/${deviceId}/programs/${number}`, { method: 'PUT', body: JSON.stringify({ cycleLength }) }).then((r) => r.json());
