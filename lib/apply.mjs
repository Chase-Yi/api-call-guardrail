// Write new skill files in place, prune files the new version no longer ships,
// keep a recoverable backup, and refresh skills-lock.json.

import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import { collectFolderFiles, computeSkillFolderHash, hashSkillFiles } from './hash.mjs';

function normalizePath(value) {
  return String(value).split('\\').join('/');
}

/** Compare the installed folder with the incoming file set. */
export function planChanges({ dir, files, prune = true }) {
  const incoming = new Map();
  for (const file of files) {
    const key = normalizePath(file.path);
    incoming.set(key, Buffer.isBuffer(file.content) ? file.content : Buffer.from(String(file.content)));
  }

  const existing = new Map();
  for (const file of collectFolderFiles(dir)) {
    existing.set(normalizePath(file.path), file.content);
  }

  const writes = [];
  let unchanged = 0;
  let bytes = 0;
  for (const [relativePath, content] of incoming) {
    const current = existing.get(relativePath);
    if (current && current.equals(content)) {
      unchanged += 1;
      continue;
    }
    writes.push({ path: relativePath, content });
    bytes += content.length;
  }

  const removals = [];
  if (prune) {
    for (const relativePath of existing.keys()) {
      if (!incoming.has(relativePath)) removals.push(relativePath);
    }
  }

  return { writes, removals, unchanged, bytes, incoming, existing };
}

function timestamp() {
  const now = new Date();
  const pad = (value) => String(value).padStart(2, '0');
  return (
    `${now.getFullYear()}${pad(now.getMonth() + 1)}${pad(now.getDate())}` +
    `-${pad(now.getHours())}${pad(now.getMinutes())}${pad(now.getSeconds())}`
  );
}

/** Copy the current folder to a temp location so an update is reversible. */
export function createBackup(dir, backupRoot) {
  const root = backupRoot || path.join(os.tmpdir(), 'api-call-guardrail-backup');
  const destination = path.join(root, `${timestamp()}-${path.basename(dir)}`);
  fs.mkdirSync(path.dirname(destination), { recursive: true });
  fs.cpSync(dir, destination, { recursive: true, force: true, errorOnExist: false });
  return destination;
}

function removeEmptyDirs(dir, root) {
  let entries;
  try {
    entries = fs.readdirSync(dir, { withFileTypes: true });
  } catch {
    return;
  }
  for (const entry of entries) {
    if (!entry.isDirectory()) continue;
    const fullPath = path.join(dir, entry.name);
    if (entry.name === '.git' || entry.name === '__pycache__' || entry.name === '__pypackages__') {
      continue;
    }
    removeEmptyDirs(fullPath, root);
    try {
      if (fs.readdirSync(fullPath).length === 0 && fullPath !== root) fs.rmdirSync(fullPath);
    } catch {
      /* not empty or not removable: leave it */
    }
  }
}

function updateLockFile(lock, { commit, computedHash }) {
  const parsed = JSON.parse(fs.readFileSync(lock.file, 'utf-8').replace(/^\uFEFF/, ''));
  const entry = parsed?.skills?.[lock.key];
  if (!entry || typeof entry !== 'object') return null;
  if (commit) entry.commit = commit;
  entry.computedHash = computedHash;
  fs.writeFileSync(lock.file, `${JSON.stringify(parsed, null, 2)}\n`, 'utf-8');
  return { file: lock.file, key: lock.key, commit: commit || entry.commit || null, computedHash };
}

/**
 * Apply an update to one installed folder.
 * @returns {{ changed: boolean, writes: number, removals: number, unchanged: number,
 *   bytes: number, backup: string|null, computedHash: string, lockUpdated: object|null }}
 */
export function applyUpdate({ target, files, options = {} }) {
  const { backup = true, prune = true, backupRoot = null, commit = null } = options;
  const plan = planChanges({ dir: target.realDir, files, prune });
  const changed = plan.writes.length > 0 || plan.removals.length > 0;

  let backupDir = null;
  if (changed && backup) backupDir = createBackup(target.realDir, backupRoot);

  for (const write of plan.writes) {
    const destination = path.join(target.realDir, write.path.split('/').join(path.sep));
    fs.mkdirSync(path.dirname(destination), { recursive: true });
    fs.writeFileSync(destination, write.content);
  }

  for (const relativePath of plan.removals) {
    const destination = path.join(target.realDir, relativePath.split('/').join(path.sep));
    try {
      fs.unlinkSync(destination);
    } catch {
      /* already gone */
    }
  }
  if (plan.removals.length) removeEmptyDirs(target.realDir, target.realDir);

  const folderFiles = collectFolderFiles(target.realDir);
  const computedHash = hashSkillFiles(folderFiles);

  let lockUpdated = null;
  if (target.lock && target.lock.editable !== false) {
    try {
      lockUpdated = updateLockFile(target.lock, { commit, computedHash });
      if (lockUpdated) target.lock.entry.commit = lockUpdated.commit;
      if (lockUpdated) target.lock.entry.computedHash = computedHash;
    } catch (error) {
      lockUpdated = { error: error.message, file: target.lock.file, key: target.lock.key };
    }
  }

  return {
    changed,
    writes: plan.writes.length,
    removals: plan.removals.length,
    unchanged: plan.unchanged,
    bytes: plan.bytes,
    backup: backupDir,
    computedHash,
    lockUpdated,
  };
}
