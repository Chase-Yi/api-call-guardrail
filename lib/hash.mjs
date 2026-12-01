// Exact port of the `skills` CLI lock-file content hash (skills-lock.json v2).
// Source of truth: vercel-labs/skills `src/skill-hash.ts`.
//
//   sort file paths by their UTF-8 bytes;
//   for each file append: path, NUL, byte length (decimal), NUL, content;
//   sha256 over the whole stream; text files (no NUL byte) get CRLF -> LF.
//
// Keeping this identical means a copy refreshed by this updater still matches
// the `computedHash` contract that `npx skills list/check/update` relies on.

import { createHash } from 'node:crypto';
import fs from 'node:fs';
import path from 'node:path';

const EXCLUDE_FILES = new Set(['metadata.json']);
const EXCLUDE_DIRS = new Set(['.git', '__pycache__', '__pypackages__']);

export function isExcludedName(name, isDirectory = false) {
  if (EXCLUDE_FILES.has(name)) return true;
  if (isDirectory && EXCLUDE_DIRS.has(name)) return true;
  return false;
}

function hasByte(buffer, byte) {
  return buffer.indexOf(byte) !== -1;
}

function hasCrlf(buffer) {
  for (let index = 0; index + 1 < buffer.length; index += 1) {
    if (buffer[index] === 0x0d && buffer[index + 1] === 0x0a) return true;
  }
  return false;
}

/** A file is text when it has no NUL byte; text files get CRLF replaced by LF. */
function normalizeLineEndings(content) {
  if (hasByte(content, 0) || !hasByte(content, 0x0d) || !hasCrlf(content)) return content;
  return Buffer.from(content.toString('latin1').replaceAll('\r\n', '\n'), 'latin1');
}

/** Hash [{ path, content }] where path is relative to the skill folder. */
export function hashSkillFiles(files) {
  const entries = files.map((file) => ({
    path: Buffer.from(String(file.path).split('\\').join('/'), 'utf-8'),
    content: normalizeLineEndings(
      Buffer.isBuffer(file.content) ? file.content : Buffer.from(String(file.content), 'utf-8')
    ),
  }));
  entries.sort((a, b) => Buffer.compare(a.path, b.path));

  const hash = createHash('sha256');
  for (const entry of entries) {
    hash.update(entry.path);
    hash.update('\0');
    hash.update(String(entry.content.length));
    hash.update('\0');
    hash.update(entry.content);
  }
  return hash.digest('hex');
}

function statOrNull(target) {
  try {
    return fs.statSync(target);
  } catch {
    return null;
  }
}

function collect(dir, prefix, root, ancestors, results) {
  let realDir;
  try {
    realDir = fs.realpathSync(dir);
  } catch {
    return;
  }
  if (ancestors.has(realDir)) return;
  const branch = new Set(ancestors);
  branch.add(realDir);

  let entries;
  try {
    entries = fs.readdirSync(dir, { withFileTypes: true });
  } catch {
    return;
  }

  for (const entry of entries) {
    if (isExcludedName(entry.name, entry.isDirectory())) continue;
    const fullPath = path.join(dir, entry.name);
    const relativePath = prefix + entry.name;
    let isDirectory = entry.isDirectory();

    if (entry.isSymbolicLink()) {
      let target = null;
      try {
        target = fs.realpathSync(fullPath);
      } catch {
        continue; // broken link
      }
      if (target !== root && !target.startsWith(root + path.sep)) continue; // leaves the folder
      const stat = statOrNull(target);
      if (!stat) continue;
      isDirectory = stat.isDirectory();
      if (isDirectory && isExcludedName(entry.name, true)) continue;
    } else if (!isDirectory && !entry.isFile()) {
      continue;
    }

    if (isDirectory) {
      collect(fullPath, `${relativePath}/`, root, branch, results);
    } else {
      try {
        results.push({ path: relativePath, content: fs.readFileSync(fullPath) });
      } catch {
        /* unreadable file: the CLI's hash also skips nothing, but we cannot do better */
      }
    }
  }
}

/** The files the skills CLI hashes for the skill folder at `dir`. */
export function collectFolderFiles(dir) {
  const root = fs.realpathSync(dir);
  const results = [];
  collect(dir, '', root, new Set(), results);
  return results;
}

export function computeSkillFolderHash(dir) {
  return hashSkillFiles(collectFolderFiles(dir));
}
