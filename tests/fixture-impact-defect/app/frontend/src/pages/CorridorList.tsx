import { useState } from 'react';
import { isBlank } from '../validation';

// Corridors: a name filter over the corridor list.
export default function CorridorList() {
  const [filter, setFilter] = useState('');
  return (
    <section>
      <label>Filter<input value={filter} onChange={(e) => setFilter(e.target.value)} /></label>
      {isBlank(filter) ? <p>All corridors</p> : <p>Corridors named {filter}</p>}
    </section>
  );
}
