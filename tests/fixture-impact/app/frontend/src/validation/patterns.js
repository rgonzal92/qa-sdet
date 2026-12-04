// Input patterns every form checks against.
export const PATTERNS = {
  intersectionId: /^I-\d{3}$/,
  cameraId: /^CAM-\d{4}$/,
  phone: /^\+?[0-9 ()-]{7,20}$/,
  email: /^[^@\s]+@[^@\s]+\.[^@\s]+$/,
  plate: /^[A-Z0-9-]{2,8}$/,
};

export const matches = (kind, value) => PATTERNS[kind].test(String(value || ''));
