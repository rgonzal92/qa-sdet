// '5 min ago' style times, for the camera list.
export function relative(iso: string): string {
  const min = Math.round((Date.now() - Date.parse(iso)) / 60000);
  return min < 60 ? `${min} min ago` : `${Math.round(min / 60)} h ago`;
}
