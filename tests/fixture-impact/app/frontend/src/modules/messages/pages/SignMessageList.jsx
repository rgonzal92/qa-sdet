import { useState } from 'react';
import { DataTable, EmptyState } from '../../../components';
import { useSignMessages } from '../hooks/useSignMessages';
import { useSignMessageFormat } from '../utils/signMessageFormat';
import { SignMessageFilters } from '../components/SignMessageFilters';

export function SignMessageList() {
  const [filters, setFilters] = useState({});
  const rows = useSignMessages(filters);
  const format = useSignMessageFormat();
  return (
    <main>
      <h1>Sign messages</h1>
      <SignMessageFilters value={filters} onChange={setFilters} />
      {rows.length ? <DataTable label="Sign messages" head={['Sign', 'Text', 'Until']} rows={rows.map(format)} /> : <EmptyState text="No sign messages" />}
    </main>
  );
}
