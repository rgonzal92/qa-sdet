// The signed-in user: a tenant (agency), a role and the tenant's capability flags.
export type Role = 'viewer' | 'operator' | 'supervisor';
export interface Session { tenant: string; role: Role; flags: string[] }
export const session = (): Session => (window as any).__session;
