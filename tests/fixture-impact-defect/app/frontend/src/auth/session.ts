export function useSession() {
  return (window as any).__session ?? { roles: [] };
}
