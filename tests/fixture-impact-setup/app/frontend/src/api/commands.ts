export type Command = { command: 'run-program' | 'restart'; program?: number };

export const sendCommand = (deviceId: string, body: Command): Promise<void> =>
  fetch(`/api/devices/${deviceId}/commands`, { method: 'POST', body: JSON.stringify(body) }).then(async (r) => {
    if (!r.ok) throw new Error((await r.json()).detail);
  });

export const loadLog = (deviceId: string): { at: string; text: string }[] =>
  JSON.parse(sessionStorage.getItem(`log-${deviceId}`) ?? '[]');
