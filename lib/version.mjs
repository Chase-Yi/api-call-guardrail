// Version reading and semantic comparison.
//
// The skill version lives in three places inside a published tree:
//   skills/api-call-guardrail/SKILL.md      frontmatter `version:`  (authoritative)
//   package.json                            `version`              (npm/npx)
//   .claude-plugin/marketplace.json         metadata.version       (plugin metadata)
// Installed copies only contain the skill folder, so SKILL.md is the version a
// user's copy can always report. Older installs have no `version:` field; those
// are treated as "unversioned" and are always eligible for an update.

const SEMVER_RE =
  /^(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?(?:\+[0-9A-Za-z.-]+)?$/;

export function parseSemver(value) {
  if (typeof value !== 'string') return null;
  const match = SEMVER_RE.exec(value.trim().replace(/^v/i, ''));
  if (!match) return null;
  return {
    major: Number(match[1]),
    minor: Number(match[2]),
    patch: Number(match[3]),
    pre: match[4] ? match[4].split('.') : [],
  };
}

export function formatSemver(parsed) {
  if (!parsed) return null;
  const base = `${parsed.major}.${parsed.minor}.${parsed.patch}`;
  return parsed.pre.length ? `${base}-${parsed.pre.join('.')}` : base;
}

function comparePre(a, b) {
  if (a.length === 0 && b.length === 0) return 0;
  // A version without a prerelease is greater than one with it.
  if (a.length === 0) return 1;
  if (b.length === 0) return -1;
  const length = Math.max(a.length, b.length);
  for (let index = 0; index < length; index += 1) {
    const left = a[index];
    const right = b[index];
    if (left === undefined) return -1;
    if (right === undefined) return 1;
    const leftNumber = /^\d+$/.test(left);
    const rightNumber = /^\d+$/.test(right);
    if (leftNumber && rightNumber) {
      const diff = Number(left) - Number(right);
      if (diff !== 0) return diff > 0 ? 1 : -1;
    } else if (leftNumber !== rightNumber) {
      return leftNumber ? -1 : 1;
    } else if (left !== right) {
      return left > right ? 1 : -1;
    }
  }
  return 0;
}

/** Returns -1, 0, or 1. Unparseable input sorts below any valid version. */
export function compareVersions(a, b) {
  const left = typeof a === 'string' ? parseSemver(a) : a;
  const right = typeof b === 'string' ? parseSemver(b) : b;
  if (!left && !right) return 0;
  if (!left) return -1;
  if (!right) return 1;
  for (const key of ['major', 'minor', 'patch']) {
    if (left[key] !== right[key]) return left[key] > right[key] ? 1 : -1;
  }
  return comparePre(left.pre, right.pre);
}

/** Frontmatter block of a Markdown file without the surrounding fences. */
export function frontmatterBlock(markdown) {
  if (typeof markdown !== 'string') return null;
  const text = markdown.replace(/^\uFEFF/, '');
  const match = /^---[ \t]*\r?\n([\s\S]*?)\r?\n---[ \t]*(?:\r?\n|$)/.exec(text);
  return match ? match[1] : null;
}

function frontmatterScalar(markdown, key) {
  const block = frontmatterBlock(markdown);
  if (!block) return null;
  const pattern = new RegExp(`^${key}[ \\t]*:[ \\t]*(.+)$`, 'm');
  const match = pattern.exec(block);
  if (!match) return null;
  const raw = match[1].trim();
  const unquoted = raw.replace(/^['"]|['"]$/g, '').trim();
  return unquoted.length ? unquoted : null;
}

export function frontmatterVersion(markdown) {
  const value = frontmatterScalar(markdown, 'version');
  return value && parseSemver(value) ? formatSemver(parseSemver(value)) : null;
}

export function frontmatterName(markdown) {
  return frontmatterScalar(markdown, 'name');
}

/**
 * Version of a skill folder given its files ([{ path, content }]).
 * SKILL.md frontmatter wins; package.json and the dashboard banner are
 * fallbacks for trees that predate the frontmatter field.
 */
export function versionFromFiles(files) {
  const byPath = new Map();
  for (const file of files) {
    byPath.set(file.path.split('\\').join('/'), file.content);
  }
  const asText = (value) =>
    Buffer.isBuffer(value) ? value.toString('utf-8') : String(value ?? '');

  const skillMd = byPath.get('SKILL.md');
  if (skillMd) {
    const fromFrontmatter = frontmatterVersion(asText(skillMd));
    if (fromFrontmatter) return { version: fromFrontmatter, source: 'SKILL.md frontmatter' };
  }

  const pkg = byPath.get('package.json');
  if (pkg) {
    try {
      const parsed = JSON.parse(asText(pkg));
      const version = parseSemver(parsed?.version);
      if (version) return { version: formatSemver(version), source: 'package.json' };
    } catch {
      /* ignore malformed package.json */
    }
  }

  const dashboard = byPath.get('scripts/dashboard_template.py');
  if (dashboard) {
    const match = /api-call-guardrail\/(\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?)/.exec(
      asText(dashboard)
    );
    if (match && parseSemver(match[1])) {
      return { version: formatSemver(parseSemver(match[1])), source: 'dashboard banner' };
    }
  }

  return { version: null, source: null };
}
