import { useMutation } from '@apollo/client';
import { SAVE_ZONE } from '../api/zones';
import { validateSpeed } from '../validation/speed';

// Bulk import: a CSV of name,speed rows; each row is checked, the bad ones listed, the good ones saved.
export default function ZoneImport() {
  const [save] = useMutation(SAVE_ZONE);
  const load = async (file: File) => {
    const rows = (await file.text()).trim().split('\n').map((l) => l.split(','));
    const bad = rows.filter(([, speed]) => validateSpeed(speed));
    rows.filter((r) => !bad.includes(r)).forEach(([name, speed]) => save({ variables: { input: { name, speed: Number(speed) } } }));
    return bad;
  };
  return <label>Zones CSV<input type="file" onChange={(e) => load(e.target.files![0])} /></label>;
}
