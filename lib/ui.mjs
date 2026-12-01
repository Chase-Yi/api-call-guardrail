// Small terminal helpers: colors, sizes, and safe stream writes.
// No dependencies on purpose: the updater must run from `npx github:...`
// without installing anything.

const CODES = {
  bold: 1,
  dim: 2,
  red: 31,
  green: 32,
  yellow: 33,
  blue: 34,
  magenta: 35,
  cyan: 36,
  gray: 90,
};

export function colorEnabled(requested) {
  if (requested === false) return false;
  if (requested === true) return true;
  if (process.env.NO_COLOR) return false;
  if (process.env.FORCE_COLOR && process.env.FORCE_COLOR !== '0') return true;
  return Boolean(process.stdout.isTTY);
}

export function makeStyler(enabled) {
  return (text, ...styles) => {
    const value = String(text);
    if (!enabled || styles.length === 0) return value;
    const codes = styles.map((style) => CODES[style] ?? style).join(';');
    return `\u001b[${codes}m${value}\u001b[0m`;
  };
}

export function formatBytes(bytes) {
  const n = Number(bytes) || 0;
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} kB`;
  return `${(n / (1024 * 1024)).toFixed(1)} MB`;
}

export function shortCommit(commit) {
  return typeof commit === 'string' && commit.length >= 7 ? commit.slice(0, 7) : commit || '';
}

/** Marks a line as an item under a section; keeps output readable when piped. */
export function indent(text, spaces = 2) {
  const pad = ' '.repeat(spaces);
  return String(text)
    .split('\n')
    .map((line) => (line.length ? pad + line : line))
    .join('\n');
}
