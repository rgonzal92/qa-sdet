import { patternName } from '../format/patternLabel';

const PATTERNS = [1, 3, 7];

export function PatternSelect({ value, onChange }) {
  return (
    <label>
      Run
      <select id="pick" value={value} onChange={e => onChange(Number(e.target.value))}>
        {PATTERNS.map(n => <option key={n} value={n}>{patternName(n)}</option>)}
      </select>
    </label>
  );
}
