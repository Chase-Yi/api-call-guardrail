// Source of new skill content: GitHub (default) or a local checkout.
//
// GitHub content is fetched as a codeload tarball of one ref. That needs no
// API token, no rate limit, and no git binary. Only the skill subfolder is
// extracted; the rest of the repository is discarded.

import fs from 'node:fs';
import path from 'node:path';
import zlib from 'node:zlib';
import { execFileSync } from 'node:child_process';
import { parseTar } from './tar.mjs';
import { versionFromFiles } from './version.mjs';

const MAX_ARCHIVE_BYTES = 64 * 1024 * 1024;
const MAX_UNPACKED_BYTES = 256 * 1024 * 1024;
const REQUEST_TIMEOUT_MS = 60_000;
const SKIPPED_DIRS = new Set([
  '.git',
  'node_modules',
  '__pycache__',
  '__pypackages__',
  '.venv',
  'venv',
]);
const SKIPPED_FILES = new Set(['metadata.json', '.DS_Store', 'Thumbs.db']);

function isSafeRelative(relativePath) {
  const normalized = relativePath.split('\\').join('/');
  if (!normalized || normalized.startsWith('/') || /^[A-Za-z]:/.test(normalized)) return false;
  return !normalized.split('/').some((part) => part === '..' || part === '');
}

async function fetchBuffer(url, { timeoutMs = REQUEST_TIMEOUT_MS } = {}) {
  if (typeof fetch !== 'function') {
    throw new Error(
      'This updater needs Node.js 18 or newer (global fetch is missing). Upgrade Node, then rerun.'
    );
  }
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    const response = await fetch(url, {
      redirect: 'follow',
      signal: controller.signal,
      headers: {
        'user-agent': 'api-call-guardrail-updater',
        accept: 'application/x-gzip, application/octet-stream, */*',
      },
    });
    if (response.status === 404) return { status: 404, buffer: null };
    if (!response.ok) {
      throw new Error(`GET ${url} failed with HTTP ${response.status} ${response.statusText}`);
    }
    const declared = Number(response.headers.get('content-length') || 0);
    if (declared > MAX_ARCHIVE_BYTES) {
      throw new Error(`archive is ${declared} bytes, larger than the ${MAX_ARCHIVE_BYTES} byte limit`);
    }
    const buffer = Buffer.from(await response.arrayBuffer());
    if (buffer.length > MAX_ARCHIVE_BYTES) {
      throw new Error(`archive is ${buffer.length} bytes, larger than the ${MAX_ARCHIVE_BYTES} byte limit`);
    }
    return { status: 200, buffer };
  } finally {
    clearTimeout(timer);
  }
}

/** Commit sha for the ref, best effort: git ls-remote first, GitHub API second. */
export function resolveCommit(owner, repo, ref) {
  const gitUrl = `https://github.com/${owner}/${repo}.git`;
  try {
    const output = execFileSync('git', ['ls-remote', '--heads', '--tags', gitUrl], {
      encoding: 'utf-8',
      timeout: 15_000,
      stdio: ['ignore', 'pipe', 'ignore'],
      windowsHide: true,
    });
    const lines = output.split(/\r?\n/).filter(Boolean).map((line) => line.split(/\s+/));
    const peeled = lines.find(([, name]) => name === `refs/tags/${ref}^{}`);
    if (peeled) return peeled[0];
    const direct = lines.find(
      ([, name]) => name === `refs/heads/${ref}` || name === `refs/tags/${ref}`
    );
    if (direct) return direct[0];
  } catch {
    /* git is optional */
  }
  return null;
}

async function resolveCommitViaApi(owner, repo, ref) {
  try {
    const { status, buffer } = await fetchBuffer(
      `https://api.github.com/repos/${owner}/${repo}/commits/${encodeURIComponent(ref)}`,
      { timeoutMs: 15_000 }
    );
    if (status !== 200 || !buffer) return null;
    const parsed = JSON.parse(buffer.toString('utf-8'));
    return typeof parsed?.sha === 'string' ? parsed.sha : null;
  } catch {
    return null;
  }
}

export async function resolveSourceCommit(owner, repo, ref) {
  return resolveCommit(owner, repo, ref) || (await resolveCommitViaApi(owner, repo, ref));
}

function refCandidates(ref) {
  if (/^[0-9a-f]{40}$/i.test(ref)) return [`${ref}`];
  const encoded = ref.split('/').map(encodeURIComponent).join('/');
  return [`refs/heads/${encoded}`, `refs/tags/${encoded}`];
}

/** Extract the skill subtree (`skillPath`) from a codeload tarball. */
export function extractSkillFromArchive(archive, skillPath) {
  // maxOutputLength stops a small archive from expanding without bound.
  const tar = zlib.gunzipSync(archive, { maxOutputLength: MAX_UNPACKED_BYTES });
  const entries = parseTar(tar);
  const wanted = skillPath.split('\\').join('/').replace(/^\/+|\/+$/g, '');
  const first = entries.find((entry) => entry.name.includes('/'));
  if (!first) throw new Error('archive did not contain a repository folder');
  const top = first.name.split('/')[0];
  const prefix = `${top}/${wanted}/`;

  const files = [];
  for (const entry of entries) {
    if (entry.type !== 'file') continue;
    if (!entry.name.startsWith(prefix)) continue;
    const relativePath = entry.name.slice(prefix.length);
    if (!isSafeRelative(relativePath)) continue;
    if (SKIPPED_FILES.has(relativePath)) continue;
    files.push({ path: relativePath, content: Buffer.from(entry.content) });
  }
  if (!files.some((file) => file.path === 'SKILL.md')) {
    throw new Error(`archive did not contain ${wanted}/SKILL.md (repository layout changed?)`);
  }
  return files;
}

/**
 * Download the skill from GitHub.
 * @returns {Promise<{ files: Array<{path: string, content: Buffer}>, version: string|null,
 *   versionSource: string|null, commit: string|null, ref: string, label: string }>}
 */
export async function loadRemoteSource({ owner, repo, ref, skillPath, withCommit = true }) {
  const attempts = refCandidates(ref);
  let archive = null;
  const failures = [];
  for (const candidate of attempts) {
    const url = `https://codeload.github.com/${owner}/${repo}/tar.gz/${candidate}`;
    let result;
    try {
      result = await fetchBuffer(url);
    } catch (error) {
      failures.push(`${candidate}: ${error.message}`);
      continue;
    }
    if (result.status === 200) {
      archive = result.buffer;
      break;
    }
  }
  if (!archive) {
    throw new Error(
      `could not download ${owner}/${repo}@${ref}` +
        (failures.length ? ` (${failures.join('; ')})` : ' (ref not found: tried branch and tag)')
    );
  }

  const files = extractSkillFromArchive(archive, skillPath);
  const { version, source } = versionFromFiles(files);
  const commit = withCommit ? await resolveSourceCommit(owner, repo, ref) : null;
  return {
    files,
    version,
    versionSource: source,
    commit,
    ref,
    label: `${owner}/${repo}@${ref}`,
  };
}

function walkLocal(dir, prefix, results) {
  for (const entry of fs.readdirSync(dir, { withFileTypes: true })) {
    const fullPath = path.join(dir, entry.name);
    const relativePath = prefix + entry.name;
    if (entry.isDirectory()) {
      if (SKIPPED_DIRS.has(entry.name)) continue;
      walkLocal(fullPath, `${relativePath}/`, results);
    } else if (entry.isFile()) {
      if (SKIPPED_FILES.has(relativePath.split('/').pop())) continue;
      results.push({ path: relativePath, content: fs.readFileSync(fullPath) });
    }
  }
  return results;
}

/** Read skill content from a local checkout (used for air-gapped installs and tests). */
export function loadLocalSource(dir) {
  const root = path.resolve(dir);
  let stat;
  try {
    stat = fs.statSync(root);
  } catch {
    throw new Error(`local source not found: ${root}`);
  }
  if (!stat.isDirectory()) throw new Error(`local source is not a directory: ${root}`);

  const candidates = [root, path.join(root, 'skills', 'api-call-guardrail')];
  const skillDir = candidates.find((candidate) => fs.existsSync(path.join(candidate, 'SKILL.md')));
  if (!skillDir) throw new Error(`${root} does not contain SKILL.md`);

  const files = walkLocal(skillDir, '', []);
  const { version, source } = versionFromFiles(files);
  return {
    files,
    version,
    versionSource: source,
    commit: null,
    ref: null,
    label: skillDir,
  };
}
