#!/usr/bin/env node
// Offline end-to-end tests for the updater CLI.
//
//   node tests/updater.e2e.mjs
//
// Every case runs the real CLI as a child process against throwaway temp
// projects, so detection, comparison, overwrite, backup, prune, and
// skills-lock.json refresh are exercised exactly as a user would run them.
// No network access is required: the "remote" side is a local fixture that is
// fed through --from.

import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import fs from 'node:fs';
import os from 'node:os';
import path from 'node:path';
import zlib from 'node:zlib';
import { fileURLToPath, pathToFileURL } from 'node:url';

const REPO_ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const CLI = path.join(REPO_ROOT, 'bin', 'cli.mjs');
const SKILL_SRC = path.join(REPO_ROOT, 'skills', 'api-call-guardrail');
const SKILL_NAME = 'api-call-guardrail';
const TMP = fs.mkdtempSync(path.join(os.tmpdir(), 'acg-updater-e2e-'));
const DEFAULT_HOME = path.join(TMP, 'default-home');
const DEFAULT_TEMP = path.join(TMP, 'default-temp');
fs.mkdirSync(DEFAULT_HOME, { recursive: true });
fs.mkdirSync(DEFAULT_TEMP, { recursive: true });

const importLib = (relative) => import(pathToFileURL(path.join(REPO_ROOT, relative)).href);
const { computeSkillFolderHash, collectFolderFiles } = await importLib('lib/hash.mjs');
const { compareVersions, parseSemver } = await importLib('lib/version.mjs');
const { parseTar } = await importLib('lib/tar.mjs');
const { extractSkillFromArchive } = await importLib('lib/source.mjs');

let passed = 0;
const failures = [];

function test(name, fn) {
  try {
    fn();
    passed += 1;
    console.log(`  ok   ${name}`);
  } catch (error) {
    failures.push({ name, error });
    console.log(`  FAIL ${name}\n       ${error.message.split('\n').join('\n       ')}`);
  }
}

function runCli(args, { cwd = TMP, env = {} } = {}) {
  const result = spawnSync(process.execPath, [CLI, ...args], {
    cwd,
    encoding: 'utf8',
    env: {
      ...process.env,
      NO_COLOR: '1',
      HOME: DEFAULT_HOME,
      USERPROFILE: DEFAULT_HOME,
      TEMP: DEFAULT_TEMP,
      TMP: DEFAULT_TEMP,
      TMPDIR: DEFAULT_TEMP,
      ...env,
    },
  });
  return {
    code: result.status,
    stdout: result.stdout || '',
    stderr: result.stderr || '',
    json: tryJson(result.stdout),
  };
}

function tryJson(text) {
  try {
    return JSON.parse(text);
  } catch {
    return null;
  }
}

function copyDir(from, to) {
  fs.cpSync(from, to, { recursive: true });
}

function makeSkill(root, { version = null, add = {}, remove = [] } = {}) {
  copyDir(SKILL_SRC, root);
  if (version) setVersion(root, version);
  for (const [relative, content] of Object.entries(add)) {
    const target = path.join(root, relative.split('/').join(path.sep));
    fs.mkdirSync(path.dirname(target), { recursive: true });
    fs.writeFileSync(target, content);
  }
  for (const relative of remove) {
    fs.rmSync(path.join(root, relative.split('/').join(path.sep)), { force: true });
  }
  return root;
}

function setVersion(dir, version) {
  const file = path.join(dir, 'SKILL.md');
  const text = fs.readFileSync(file, 'utf8');
  const next = /^version:\s*.*$/m.test(text)
    ? text.replace(/^version:\s*.*$/m, `version: ${version}`)
    : text.replace(/^---\r?\n([\s\S]*?)\r?\n---/, (block, body) => `---\n${body}\nversion: ${version}\n---`);
  fs.writeFileSync(file, next);
}

function readVersion(dir) {
  const text = fs.readFileSync(path.join(dir, 'SKILL.md'), 'utf8');
  const match = /^version:\s*(.+)$/m.exec(text);
  return match ? match[1].trim() : null;
}

function hashOf(dir) {
  return computeSkillFolderHash(dir);
}

function backupsIn(root) {
  const dir = path.join(root, 'api-call-guardrail-backup');
  return fs.existsSync(dir) ? fs.readdirSync(dir) : [];
}

function linkDir(target, link, type) {
  fs.mkdirSync(path.dirname(link), { recursive: true });
  fs.symlinkSync(target, link, type);
}

console.log(`api-call-guardrail updater e2e · ${TMP}`);

// ---------------------------------------------------------------------------
// Fixtures
// ---------------------------------------------------------------------------
const REMOTE = makeSkill(path.join(TMP, 'remote-src'), {
  version: '9.9.9',
  add: { 'scripts/new_helper.py': 'print("new")\n' },
  remove: ['scripts/scan_policy.py'],
});
const remoteHash = hashOf(REMOTE);

// ---------------------------------------------------------------------------
// 1. Static CLI surface
// ---------------------------------------------------------------------------
test('--help exits 0 and lists the three commands', () => {
  const result = runCli(['--help']);
  assert.equal(result.code, 0);
  assert.match(result.stdout, /update/);
  assert.match(result.stdout, /check/);
  assert.match(result.stdout, /list/);
});

test('--version prints the package version', () => {
  const pkg = JSON.parse(fs.readFileSync(path.join(REPO_ROOT, 'package.json'), 'utf8'));
  const result = runCli(['--version']);
  assert.equal(result.code, 0);
  assert.equal(result.stdout.trim(), pkg.version);
});

test('unknown option exits 2', () => {
  const result = runCli(['--nope']);
  assert.equal(result.code, 2);
  assert.match(result.stderr, /unknown option/);
});

test('version comparison handles order, prefixes, and prereleases', () => {
  assert.equal(compareVersions('2.13.0', '2.10.1'), 1);
  assert.equal(compareVersions('v2.13.0', '2.13.0'), 0);
  assert.equal(compareVersions('2.13.0', '2.13.0-rc.1'), 1);
  assert.equal(compareVersions('2.13.0-rc.1', '2.13.0-rc.2'), -1);
  assert.equal(compareVersions('2.13.0-rc.10', '2.13.0-rc.2'), 1);
  assert.equal(parseSemver('not-a-version'), null);
});

test('tar reader keeps files, drops pax global header', () => {
  const buffer = buildTarGz([
    { name: 'repo-main/skills/api-call-guardrail/SKILL.md', content: '---\nname: x\n---\n' },
    { name: 'repo-main/skills/api-call-guardrail/scripts/a.py', content: 'a = 1\n' },
    { name: 'repo-main/README.md', content: 'outside the skill\n' },
  ]);
  const entries = parseTar(zlib.gunzipSync(buffer));
  assert.ok(entries.every((entry) => !entry.name.includes('pax')));
  const files = extractSkillFromArchive(buffer, 'skills/api-call-guardrail');
  assert.deepEqual(files.map((file) => file.path).sort(), ['SKILL.md', 'scripts/a.py']);
});

// ---------------------------------------------------------------------------
// 2. Basic update / idempotence / backup
// ---------------------------------------------------------------------------
const backupRoot = path.join(TMP, 'backups');
const basic = makeSkill(path.join(TMP, 'basic', '.agents', 'skills', SKILL_NAME), { version: '1.0.0' });
const basicHashBefore = hashOf(basic);

test('check reports update available without writing (exit 1)', () => {
  const result = runCli(['check', '--from', REMOTE, '--dir', basic]);
  assert.equal(result.code, 1, result.stdout + result.stderr);
  assert.match(result.stdout, /update available/);
  assert.equal(hashOf(basic), basicHashBefore);
});

test('list shows the installed version', () => {
  const result = runCli(['list', '--dir', basic, '--json']);
  assert.equal(result.code, 0);
  assert.equal(result.json.targets.length, 1);
  assert.equal(result.json.targets[0].version, '1.0.0');
});

test('update overwrites older files, prunes removed files, keeps a backup', () => {
  const result = runCli(['update', '--from', REMOTE, '--dir', basic], {
    env: { TEMP: backupRoot, TMP: backupRoot, TMPDIR: backupRoot },
  });
  assert.equal(result.code, 0, result.stdout + result.stderr);
  assert.equal(readVersion(basic), '9.9.9');
  assert.ok(fs.existsSync(path.join(basic, 'scripts', 'new_helper.py')));
  assert.ok(!fs.existsSync(path.join(basic, 'scripts', 'scan_policy.py')));
  assert.equal(hashOf(basic), remoteHash);

  const backups = backupsIn(backupRoot);
  assert.equal(backups.length, 1, `expected one backup, got ${backups.length}`);
  const backupDir = path.join(backupRoot, 'api-call-guardrail-backup', backups[0]);
  assert.equal(readVersion(backupDir), '1.0.0');
  assert.ok(fs.existsSync(path.join(backupDir, 'scripts', 'scan_policy.py')));
});

test('second update is a no-op with exit 0 and no backup', () => {
  const before = fs.statSync(path.join(basic, 'SKILL.md')).mtimeMs;
  const result = runCli(['update', '--from', REMOTE, '--dir', basic], {
    env: { TEMP: backupRoot, TMP: backupRoot, TMPDIR: backupRoot },
  });
  assert.equal(result.code, 0, result.stdout + result.stderr);
  assert.match(result.stdout, /up to date/);
  assert.equal(fs.statSync(path.join(basic, 'SKILL.md')).mtimeMs, before);
  assert.equal(backupsIn(backupRoot).length, 1);
});

// ---------------------------------------------------------------------------
// 3. Drift / local-newer / force
// ---------------------------------------------------------------------------
test('same version with different content is drift, skipped without --force', () => {
  const drifted = makeSkill(path.join(TMP, 'drift', 'skill'), { version: '9.9.9' });
  fs.appendFileSync(path.join(drifted, 'scripts', 'new_helper.py'), '# local edit\n');
  const driftedHash = hashOf(drifted);

  const check = runCli(['check', '--from', REMOTE, '--dir', drifted]);
  assert.equal(check.code, 0, check.stdout + check.stderr);
  assert.match(check.stdout, /content drift/);

  const update = runCli(['update', '--from', REMOTE, '--dir', drifted, '--no-backup']);
  assert.equal(update.code, 1, update.stdout + update.stderr);
  assert.equal(hashOf(drifted), driftedHash);

  const forced = runCli(['update', '--from', REMOTE, '--dir', drifted, '--force', '--no-backup']);
  assert.equal(forced.code, 0, forced.stdout + forced.stderr);
  assert.equal(hashOf(drifted), remoteHash);
});

test('CRLF line endings in the installed copy still count as up to date', () => {
  const crlf = path.join(TMP, 'crlf', 'skill');
  copyDir(REMOTE, crlf);
  for (const file of collectFolderFiles(crlf)) {
    const target = path.join(crlf, file.path.split('/').join(path.sep));
    const text = file.content.toString('latin1').replace(/\r\n/g, '\n').replace(/\n/g, '\r\n');
    fs.writeFileSync(target, Buffer.from(text, 'latin1'));
  }
  const result = runCli(['check', '--from', REMOTE, '--dir', crlf]);
  assert.equal(result.code, 0, result.stdout + result.stderr);
  assert.match(result.stdout, /up to date/);
});

test('update never touches a .git folder inside the skill directory', () => {
  const cloned = makeSkill(path.join(TMP, 'cloned', 'skill'), { version: '1.0.0' });
  fs.mkdirSync(path.join(cloned, '.git', 'refs'), { recursive: true });
  fs.writeFileSync(path.join(cloned, '.git', 'config'), '[core]\n');
  const result = runCli(['update', '--from', REMOTE, '--dir', cloned, '--no-backup']);
  assert.equal(result.code, 0, result.stdout + result.stderr);
  assert.ok(fs.existsSync(path.join(cloned, '.git', 'config')));
  assert.ok(fs.existsSync(path.join(cloned, '.git', 'refs')));
});

test('local newer than source is skipped unless --force downgrades', () => {
  const ahead = makeSkill(path.join(TMP, 'ahead', 'skill'), { version: '99.0.0' });
  const skipped = runCli(['update', '--from', REMOTE, '--dir', ahead, '--no-backup']);
  assert.equal(skipped.code, 1, skipped.stdout + skipped.stderr);
  assert.match(skipped.stdout, /local is newer/);
  assert.equal(readVersion(ahead), '99.0.0');

  const forced = runCli(['update', '--from', REMOTE, '--dir', ahead, '--force', '--no-backup']);
  assert.equal(forced.code, 0, forced.stdout + forced.stderr);
  assert.equal(readVersion(ahead), '9.9.9');
});

test('unversioned copies (SKILL.md only) are updated', () => {
  const legacy = path.join(TMP, 'legacy', 'skill');
  fs.mkdirSync(legacy, { recursive: true });
  fs.writeFileSync(path.join(legacy, 'SKILL.md'), `---\nname: ${SKILL_NAME}\ndescription: old\n---\n\nold body\n`);
  const result = runCli(['update', '--from', REMOTE, '--dir', legacy, '--no-backup']);
  assert.equal(result.code, 0, result.stdout + result.stderr);
  assert.equal(readVersion(legacy), '9.9.9');
  assert.ok(fs.existsSync(path.join(legacy, 'scripts', 'new_helper.py')));
});

test('--dry-run and --no-prune control what is written', () => {
  const dry = makeSkill(path.join(TMP, 'dry', 'skill'), { version: '1.0.0' });
  const dryHash = hashOf(dry);
  const dryRun = runCli(['update', '--from', REMOTE, '--dir', dry, '--dry-run']);
  assert.equal(dryRun.code, 0, dryRun.stdout + dryRun.stderr);
  assert.match(dryRun.stdout, /would update/);
  assert.equal(hashOf(dry), dryHash);

  const keep = makeSkill(path.join(TMP, 'keep', 'skill'), {
    version: '1.0.0',
    add: { 'scripts/retired.py': '# should survive --no-prune\n' },
  });
  const noPrune = runCli(['update', '--from', REMOTE, '--dir', keep, '--no-prune', '--no-backup']);
  assert.equal(noPrune.code, 0, noPrune.stdout + noPrune.stderr);
  assert.ok(fs.existsSync(path.join(keep, 'scripts', 'retired.py')));
});

// ---------------------------------------------------------------------------
// 4. Detection through skills-lock.json, junctions, and conventions
// ---------------------------------------------------------------------------
test('auto-detects a locked install, follows the junction, and refreshes the lock', () => {
  const project = path.join(TMP, 'proj');
  const install = makeSkill(path.join(project, '.agents', 'skills', SKILL_NAME), { version: '1.0.0' });
  const junction = path.join(project, '.claude', 'skills', SKILL_NAME);
  linkDir(install, junction, process.platform === 'win32' ? 'junction' : 'dir');
  const lockFile = path.join(project, 'skills-lock.json');
  fs.writeFileSync(
    lockFile,
    `${JSON.stringify(
      {
        version: 2,
        skills: {
          [SKILL_NAME]: {
            source: 'Y-Chase/api-call-guardrail',
            commit: '1111111111111111111111111111111111111111',
            sourceType: 'github',
            skillPath: `skills/${SKILL_NAME}/SKILL.md`,
            computedHash: hashOf(install),
          },
        },
      },
      null,
      2
    )}\n`
  );
  fs.mkdirSync(path.join(project, 'src'), { recursive: true });

  const result = runCli(['update', '--from', REMOTE, '--json'], { cwd: path.join(project, 'src') });
  assert.equal(result.code, 0, result.stdout + result.stderr);
  assert.equal(result.json.targets.length, 1, 'junction and target must dedupe to one entry');
  assert.equal(result.json.targets[0].dir.toLowerCase(), fs.realpathSync(install).toLowerCase());
  assert.equal(result.json.targets[0].status, 'updated');

  const lock = JSON.parse(fs.readFileSync(lockFile, 'utf8'));
  assert.equal(lock.skills[SKILL_NAME].computedHash, remoteHash);
  assert.equal(
    lock.skills[SKILL_NAME].commit,
    '1111111111111111111111111111111111111111',
    'a local --from update must not invent a commit'
  );
  assert.equal(readVersion(junction), '9.9.9', 'junction must still resolve to updated content');
});

test('detects a convention-only install with no lock file', () => {
  const project = path.join(TMP, 'proj2');
  makeSkill(path.join(project, '.claude', 'skills', SKILL_NAME), { version: '1.0.0' });
  const result = runCli(['update', '--from', REMOTE, '--no-backup', '--json'], { cwd: project });
  assert.equal(result.code, 0, result.stdout + result.stderr);
  assert.equal(result.json.targets.length, 1);
  assert.equal(result.json.targets[0].scope, 'project');
});

test('--dir accepts a project root, not just the skill folder', () => {
  const project = path.join(TMP, 'proj3');
  makeSkill(path.join(project, '.agents', 'skills', SKILL_NAME), { version: '1.0.0' });
  const result = runCli(['update', '--from', REMOTE, '--dir', project, '--no-backup', '--json']);
  assert.equal(result.code, 0, result.stdout + result.stderr);
  assert.equal(result.json.targets[0].status, 'updated');
});

test('finds global installs in a custom home, and scope flags filter them', () => {
  const home = path.join(TMP, 'home');
  makeSkill(path.join(home, '.claude', 'skills', SKILL_NAME), { version: '1.0.0' });
  const elsewhere = path.join(TMP, 'elsewhere');
  fs.mkdirSync(elsewhere, { recursive: true });
  const env = { HOME: home, USERPROFILE: home };

  const all = runCli(['update', '--from', REMOTE, '--no-backup', '--json'], { cwd: elsewhere, env });
  assert.equal(all.code, 0, all.stdout + all.stderr);
  assert.equal(all.json.targets.length, 1);
  assert.equal(all.json.targets[0].scope, 'global');

  const projectOnly = runCli(['update', '--from', REMOTE, '--no-backup', '--project', '--json'], {
    cwd: elsewhere,
    env,
  });
  assert.equal(projectOnly.code, 3, projectOnly.stdout + projectOnly.stderr);

  const globalOnly = runCli(['check', '--from', REMOTE, '--global', '--json'], { cwd: elsewhere, env });
  assert.equal(globalOnly.code, 0);
  assert.equal(globalOnly.json.targets[0].scope, 'global');
});

test('a lock that points at another repository is ignored unless --repo matches', () => {
  const project = path.join(TMP, 'fork');
  const install = makeSkill(path.join(project, '.agents', 'skills', SKILL_NAME), { version: '1.0.0' });
  fs.writeFileSync(
    path.join(project, 'skills-lock.json'),
    `${JSON.stringify(
      {
        version: 2,
        skills: {
          [SKILL_NAME]: {
            source: 'someone/else',
            sourceType: 'github',
            skillPath: `skills/${SKILL_NAME}/SKILL.md`,
            computedHash: hashOf(install),
          },
        },
      },
      null,
      2
    )}\n`
  );

  const noMatch = runCli(['update', '--from', REMOTE, '--json'], { cwd: project });
  assert.equal(noMatch.code, 3, noMatch.stdout + noMatch.stderr);

  const withRepo = runCli(
    ['update', '--from', REMOTE, '--repo', 'someone/else', '--no-backup', '--json'],
    { cwd: project }
  );
  assert.equal(withRepo.code, 0, withRepo.stdout + withRepo.stderr);
  assert.equal(withRepo.json.targets[0].status, 'updated');
});

test('no installed skill exits 3 with install hints', () => {
  const empty = path.join(TMP, 'empty');
  fs.mkdirSync(empty, { recursive: true });
  const result = runCli(['update', '--from', REMOTE], { cwd: empty });
  assert.equal(result.code, 3);
  assert.match(result.stderr, /npx skills add/);
});

// ---------------------------------------------------------------------------
// 5. JSON contract
// ---------------------------------------------------------------------------
test('--json update output carries source, targets, and summary', () => {
  const project = path.join(TMP, 'proj4');
  makeSkill(path.join(project, '.agents', 'skills', SKILL_NAME), { version: '1.0.0' });
  const result = runCli(['update', '--from', REMOTE, '--no-backup', '--json'], { cwd: project });
  assert.equal(result.code, 0, result.stdout + result.stderr);
  const payload = result.json;
  assert.equal(payload.ok, true);
  assert.equal(payload.command, 'update');
  assert.equal(payload.summary.updated, 1);
  assert.equal(payload.targets[0].remoteVersion, '9.9.9');
  assert.equal(payload.targets[0].status, 'updated');
  assert.equal(payload.targets[0].computedHash, remoteHash);
  assert.equal(payload.source.version, '9.9.9');
  assert.ok(Array.isArray(collectFolderFiles(path.join(project, '.agents', 'skills', SKILL_NAME))));
});

// ---------------------------------------------------------------------------
// Summary
// ---------------------------------------------------------------------------
console.log('');
if (failures.length) {
  console.log(`${passed} passed, ${failures.length} failed`);
  for (const failure of failures) {
    console.log('');
    console.log(`FAILED: ${failure.name}`);
    console.log(failure.error.stack);
  }
  process.exitCode = 1;
} else {
  console.log(`UPDATER_E2E_PASS (${passed} checks)`);
  fs.rmSync(TMP, { recursive: true, force: true });
}

// ---------------------------------------------------------------------------
// Helpers
// ---------------------------------------------------------------------------
function buildTarGz(entries) {
  const chunks = [];
  for (const entry of entries) {
    const content = Buffer.from(entry.content, 'utf8');
    const header = Buffer.alloc(512, 0);
    header.write(entry.name, 0, 100, 'utf8');
    header.write('0000644\0', 100, 8, 'ascii');
    header.write('0000000\0', 108, 8, 'ascii');
    header.write('0000000\0', 116, 8, 'ascii');
    header.write(`${content.length.toString(8).padStart(11, '0')}\0`, 124, 12, 'ascii');
    header.write('00000000000\0', 136, 12, 'ascii');
    header.write('        ', 148, 8, 'ascii');
    header.write('0', 156, 1, 'ascii');
    header.write('ustar\0', 257, 6, 'ascii');
    header.write('00', 263, 2, 'ascii');
    let sum = 0;
    for (const byte of header) sum += byte;
    header.write(`${sum.toString(8).padStart(6, '0')}\0 `, 148, 8, 'ascii');
    chunks.push(header, content);
    const pad = (512 - (content.length % 512)) % 512;
    if (pad) chunks.push(Buffer.alloc(pad));
  }
  chunks.push(Buffer.alloc(1024));
  return zlib.gzipSync(Buffer.concat(chunks));
}
