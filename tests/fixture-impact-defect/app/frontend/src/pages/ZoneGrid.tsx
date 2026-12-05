import { useMutation, useQuery } from '@apollo/client';
import { GET_ZONES, SAVE_ZONE } from '../api/zones';
import { validateSpeed } from '../validation';

// The zones list: a zone's speed is edited in place (double-click the cell, Enter saves).
export default function ZoneGrid() {
  const { data } = useQuery(GET_ZONES);
  const [save] = useMutation(SAVE_ZONE);
  const commit = (zone, value: string) => {
    const problem = validateSpeed(value);
    if (problem) return alert(problem);
    save({ variables: { input: { id: zone.id, name: zone.name, speed: Number(value) } } });
  };
  return (
    <table>
      <thead><tr><th>Zone</th><th>Speed limit</th></tr></thead>
      <tbody>
        {(data?.zones ?? []).map((z) => (
          <tr key={z.id}><td>{z.name}</td><td contentEditable onBlur={(e) => commit(z, e.currentTarget.textContent ?? '')}>{z.speed}</td></tr>
        ))}
      </tbody>
    </table>
  );
}
