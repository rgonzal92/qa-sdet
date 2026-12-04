import { lazy } from 'react';

const agency = () => new URLSearchParams(location.search).get('agency') || 'north';
const WIDGETS = ['summary'];
// each report widget is its own chunk, loaded by name
const widget = name => lazy(() => import(`../widgets/${name}.js`));

export function ReportsPage() {
  return (
    <main>
      <a id="csv" href={`/api/exports/timing.csv?agency=${agency()}`} download="timing.csv">Download timing CSV</a>
      {WIDGETS.map(name => { const W = widget(name); return <W key={name} />; })}
    </main>
  );
}
