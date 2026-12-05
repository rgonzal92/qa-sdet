import { relative } from '../format/relative';

// Cameras: the Last image column says how long ago each camera sent a frame.
export function CameraList({ cameras = [] }) {
  return <table><tbody>{cameras.map((c) => <tr key={c.id}><td>{c.name}</td><td>{relative(c.lastImage)}</td></tr>)}</tbody></table>;
}
