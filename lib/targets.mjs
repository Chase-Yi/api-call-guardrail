// Find installed copies of the skill.
//
// Layout produced by the `skills` CLI (verified against skills-lock.json v2 and
// the global ~/.agents/.skill-lock.json v3):
//
//   <project>/.agents/skills/<name>/            canonical copy
//   <project>/.claude/skills/<name>             junction onto the canonical copy
//   <project>/skills-lock.json                  v2 lock: skillPath is SOURCE-relative
//   ~/.agents/skills/<name>/                    canonical global copy
//   ~/.agents/.skill-lock.json                  v3 global lock (tree sha, read-only here)
//   ~/.claude/skills/<name>                     junction onto the global copy
//
// The lock tells us which repository a copy came from; the folder itself tells
// us which version is installed. Junction targets are deduplicated by realpath
// so one skill is updated once.

import fs from 'node:fs';
import path from 'node:path';
import { frontmatterName } from './version.mjs';

export const PROJECT_SKILL_DIRS = [
  '.agents/skills',
  '.claude/skills',
  '.github/skills',
  '.copilot/skills',
  '.codex/skills',
  '.cursor/skills',
  '.opencode/skills',
  '.windsurf/skills',
  '.cline/skills',
];

export const HOME_SKILL_DIRS = [
  '.agents/skills',
  '.claude/skills',
  '.copilot/skills',
  '.codex/skills',
  '.cursor/skills',
  '.opencode/skills',
  '.windsurf/skills',
  '.config/opencode/skills',
];

/** Lock files the skills CLI may leave behind, relative to a root folder. */
const LOCK_CANDIDATES = [
  { relative: 'skills-lock.json', kind: 'project' },
  { relative: path.join('.agents', '.skill-lock.json'), kind: 'global' },
];

export function normalizeRepo(value) {
  if (!value) return null;
  let text = String(value).trim();
  text = text.replace(/^git\+/i, '');
  text = text.replace(/^github:/i, '');
  text = text.replace(/^https?:\/\/github\.com\//i, '');
  text = text.replace(/^ssh:\/\/git@github\.com\//i, '');
  text = text.replace(/^git@github\.com:/i, '');
  text = text.replace(/\.git$/i, '').replace(/\/+$/, '');
  const parts = text.split('/').filter(Boolean);
  if (parts.length < 2) return null;
  return `${parts[0]}/${parts[1]}`.toLowerCase();
}

function pathExists(target) {
  try {
    return fs.statSync(target).isDirectory();
  } catch {
    return false;
  }
}

function samePath(a, b) {
  return path.resolve(a).toLowerCase() === path.resolve(b).toLowerCase();
}

function safeRealpath(dir) {
  try {
    return fs.realpathSync(dir);
  } catch {
    return path.resolve(dir);
  }
}

function readSkillFrontmatter(dir) {
  try {
    return frontmatterName(fs.readFileSync(path.join(dir, 'SKILL.md'), 'utf-8'));
  } catch {
    return null;
  }
}

function skillMatches(dir, skillName) {
  const name = readSkillFrontmatter(dir);
  if (name) return name === skillName;
  try {
    fs.accessSync(path.join(dir, 'SKILL.md'));
  } catch {
    return false;
  }
  return path.basename(dir) === skillName;
}

function ancestorsOf(start) {
  const chain = [];
  let current = path.resolve(start);
  for (;;) {
    chain.push(current);
    const parent = path.dirname(current);
    if (parent === current) break;
    current = parent;
  }
  return chain;
}

function readLock(file) {
  let raw;
  try {
    raw = fs.readFileSync(file, 'utf-8');
  } catch {
    return null;
  }
  try {
    const parsed = JSON.parse(raw.replace(/^\uFEFF/, ''));
    if (!parsed || typeof parsed !== 'object' || !parsed.skills || typeof parsed.skills !== 'object') {
      return null;
    }
    return parsed;
  } catch {
    return null;
  }
}

/**
 * Lock entry for this skill under `root`.
 * `editable` is only true for the v2 project lock, whose `computedHash` we can
 * recompute locally. The v3 global lock tracks a GitHub tree sha, so it is left
 * for the skills CLI to refresh.
 */
function findLockEntry({ root, skillName, wantedRepo }) {
  for (const candidate of LOCK_CANDIDATES) {
    const file = path.join(root, candidate.relative);
    const lock = readLock(file);
    if (!lock) continue;
    for (const [key, entry] of Object.entries(lock.skills)) {
      if (!entry || typeof entry !== 'object') continue;
      if (key !== skillName && entry.skillName !== skillName) continue;
      const entryRepo = normalizeRepo(entry.source);
      return {
        file,
        key,
        entry,
        kind: candidate.kind,
        repo: entryRepo,
        repoMatches: !wantedRepo || !entryRepo || entryRepo === wantedRepo,
        editable:
          candidate.kind === 'project' &&
          typeof entry.computedHash === 'string' &&
          entry.computedHash.length > 0,
      };
    }
  }
  return null;
}

/** Locate the skill folder when the user passed a project root or a skill folder. */
export function resolveExplicitDir(input, skillName) {
  const root = path.resolve(input);
  if (!pathExists(root)) throw new Error(`--dir path does not exist: ${root}`);
  const candidates = [
    root,
    path.join(root, 'skills', skillName),
    path.join(root, '.agents', 'skills', skillName),
    path.join(root, '.claude', 'skills', skillName),
    path.join(root, '.github', 'skills', skillName),
  ];
  for (const candidate of candidates) {
    if (skillMatches(candidate, skillName)) return candidate;
  }
  throw new Error(
    `--dir ${root} does not contain an installed ${skillName} skill ` +
      `(looked for SKILL.md in ${candidates.join(', ')})`
  );
}

/**
 * @returns {Array<{
 *   dir: string, realDir: string, scope: 'project'|'global', origin: string,
 *   root: string, lock: object|null, aliases: string[]
 * }>}
 */
export function detectTargets({
  skillName,
  repo,
  explicitDir,
  cwd = process.cwd(),
  home = process.env.HOME || process.env.USERPROFILE || '',
  scope = 'all',
  warn = () => {},
}) {
  const wantedRepo = normalizeRepo(repo);
  const targets = [];
  const seen = new Map();

  const add = ({ dir, targetScope, origin, root, lock = null }) => {
    if (!skillMatches(dir, skillName)) return;
    const realDir = safeRealpath(dir);
    const key = realDir.toLowerCase();
    const existing = seen.get(key);
    if (existing) {
      if (dir !== realDir && !existing.aliases.includes(dir)) existing.aliases.push(dir);
      if (lock && !existing.lock) existing.lock = lock;
      return;
    }
    const target = {
      dir,
      realDir,
      scope: targetScope,
      origin,
      root,
      lock,
      aliases: dir !== realDir ? [dir] : [],
    };
    seen.set(key, target);
    targets.push(target);
  };

  if (explicitDir) {
    const dir = resolveExplicitDir(explicitDir, skillName);
    const realDir = safeRealpath(dir);
    let lock = null;
    for (const ancestor of ancestorsOf(dir)) {
      const candidate = findLockEntry({ root: ancestor, skillName, wantedRepo });
      if (!candidate) continue;
      const lockDir = path.join(ancestor, '.agents', 'skills', candidate.key);
      if (safeRealpath(lockDir).toLowerCase() === realDir.toLowerCase()) {
        lock = candidate;
        break;
      }
    }
    const homePrefix = home ? path.resolve(home).toLowerCase() + path.sep : null;
    const cwdPrefix = path.resolve(cwd).toLowerCase() + path.sep;
    const resolvedDir = realDir.toLowerCase();
    const isGlobal = Boolean(
      homePrefix && resolvedDir.startsWith(homePrefix) && !resolvedDir.startsWith(cwdPrefix)
    );
    add({
      dir,
      targetScope: isGlobal ? 'global' : 'project',
      origin: 'explicit',
      root: dir,
      lock,
    });
    return targets;
  }

  const roots = [];
  const rootSeen = new Set();
  const pushRoot = (root) => {
    const key = path.resolve(root).toLowerCase();
    if (rootSeen.has(key)) return;
    rootSeen.add(key);
    roots.push(root);
  };
  for (const ancestor of ancestorsOf(cwd)) pushRoot(ancestor);
  const homeResolved = home ? path.resolve(home) : null;
  if (homeResolved && pathExists(homeResolved)) pushRoot(homeResolved);

  for (const root of roots) {
    const isHome = homeResolved ? samePath(root, homeResolved) : false;
    const lock = findLockEntry({ root, skillName, wantedRepo });
    if (lock && !lock.repoMatches) {
      warn(
        `${lock.file}: ${skillName} was installed from ${lock.entry.source}; skipping it here ` +
          `(rerun with --repo ${lock.entry.source} to update that install)`
      );
      continue;
    }

    const installName = lock?.key || skillName;
    const canonical = path.join(root, '.agents', 'skills', installName);
    if (pathExists(canonical)) {
      add({
        dir: canonical,
        targetScope: isHome ? 'global' : 'project',
        origin: lock ? path.basename(lock.file) : '.agents/skills',
        root,
        lock,
      });
    }

    for (const relative of PROJECT_SKILL_DIRS) {
      const dir = path.join(root, relative.split('/').join(path.sep), installName);
      if (!pathExists(dir)) continue;
      add({ dir, targetScope: isHome ? 'global' : 'project', origin: relative, root, lock });
    }

    if (isHome) {
      for (const relative of HOME_SKILL_DIRS) {
        const dir = path.join(root, relative.split('/').join(path.sep), installName);
        if (!pathExists(dir)) continue;
        add({ dir, targetScope: 'global', origin: `~/${relative}`, root, lock });
      }
    }
  }

  return targets.filter((target) => {
    if (scope === 'global') return target.scope === 'global';
    if (scope === 'project') return target.scope === 'project';
    return true;
  });
}
