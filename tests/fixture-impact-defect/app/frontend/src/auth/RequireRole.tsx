import { useSession } from './session';

export function RequireRole({ role, children }) {
  return useSession().roles.includes(role) ? children : <p>You need the {role} role.</p>;
}
