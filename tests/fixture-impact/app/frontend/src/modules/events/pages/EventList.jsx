import { useState } from 'react';
import { DataTable, EmptyState } from '../../../components';
import { useEvents } from '../hooks/useEvents';
import { useEventFormat } from '../utils/eventFormat';
import { EventFilters } from '../components/EventFilters';

export function EventList() {
  const [filters, setFilters] = useState({});
  const rows = useEvents(filters);
  const format = useEventFormat();
  return (
    <main>
      <h1>Events</h1>
      <EventFilters value={filters} onChange={setFilters} />
      {rows.length ? <DataTable label="Events" head={['Name', 'Venue', 'Starts']} rows={rows.map(format)} /> : <EmptyState text="No events" />}
    </main>
  );
}
