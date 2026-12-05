export async function saveTiming(body: object) {
  const res = await fetch('/api/timing', { method: 'PUT', body: JSON.stringify(body), headers: { 'Content-Type': 'application/json' } });
  if (!res.ok) throw new Error((await res.json()).message);
  return res.json();
}
