import { getAudit } from '../api/signals';
import { DataTable } from '../components';

export function AuditLog() {
  return <DataTable label="Audit log" head={['When', 'Who', 'What']} rows={getAudit().map(r => [r.when, r.who, r.what])} />;
}
