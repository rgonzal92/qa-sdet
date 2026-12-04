// A plain table: every list page draws its rows with it.
export function DataTable({ label, head, rows }) {
  return (
    <table aria-label={label}>
      <thead><tr>{head.map(h => <th key={h}>{h}</th>)}</tr></thead>
      <tbody>{rows.map((r, i) => <tr key={i}>{r.map((c, j) => <td key={j}>{c}</td>)}</tr>)}</tbody>
    </table>
  );
}
