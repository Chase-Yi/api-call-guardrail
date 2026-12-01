#!/usr/bin/env node
// api-call-guardrail updater
//
//   npx --allow-git=all -y github:Y-Chase/api-call-guardrail update
//
// `--allow-git=all` is required because npm 11.6 and newer refuse git
// dependencies by default (EALLOWGIT). Older npm versions ignore the flag.
//
// Finds installed copies of the skill, compares them with the newest content on
// GitHub, and overwrites older copies in place (backup + skills-lock.json
// refresh included). No dependencies beyond Node.js 18.

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

import { colorEnabled, formatBytes, makeStyler, shortCommit } from '../lib/ui.mjs';
import { compareVersions, versionFromFiles } from '../lib/version.mjs';
import { collectFolderFiles, hashSkillFiles } from '../lib/hash.mjs';
import { detectTargets } from '../lib/targets.mjs';
import { loadLocalSource, loadRemoteSource } from '../lib/source.mjs';
import { applyUpdate } from '../lib/apply.mjs';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const PACKAGE = JSON.parse(fs.readFileSync(path.join(HERE, '..', 'package.json'), 'utf-8'));
const UPDATER_VERSION = PACKAGE.version;

const SKILL_NAME = 'api-call-guardrail';
const DEFAULT_REPO = 'Y-Chase/api-call-guardrail';
const DEFAULT_REF = 'main';
const SKILL_PATH = 'skills/api-call-guardrail';

const EXIT = { OK: 0, ATTENTION: 1, ERROR: 2, NOT_FOUND: 3 };

class UsageError extends Error {}

function parseArgs(argv) {
  const options = {
    command: null,
    dir: null,
    repo: DEFAULT_REPO,
    ref: DEFAULT_REF,
    from: null,
    check: false,
    dryRun: false,
    force: false,
    backup: true,
    prune: true,
    scope: 'all',
    json: false,
    color: undefined,
    quiet: false,
    help: false,
    version: false,
  };
  const positionals = [];

  for (let index = 0; index < argv.length; index += 1) {
    let arg = argv[index];
    if (arg === '--') {
      positionals.push(...argv.slice(index + 1));
      break;
    }
    if (!arg.startsWith('-')) {
      positionals.push(arg);
      continue;
    }

    let inlineValue = null;
    if (arg.startsWith('--') && arg.includes('=')) {
      const equals = arg.indexOf('=');
      inlineValue = arg.slice(equals + 1);
      arg = arg.slice(0, equals);
    }
    const value = () => {
      if (inlineValue !== null) return inlineValue;
      index += 1;
      if (index >= argv.length) throw new UsageError(`missing value for ${arg}`);
      return argv[index];
    };

    switch (arg) {
      case '-h':
      case '--help':
        options.help = true;
        break;
      case '-v':
      case '--version':
        options.version = true;
        break;
      case '-d':
      case '--dir':
        options.dir = value();
        break;
      case '--repo':
        options.repo = value();
        break;
      case '-r':
      case '--ref':
        options.ref = value();
        break;
      case '--from':
        options.from = value();
        break;
      case '--check':
        options.check = true;
        break;
      case '-n':
      case '--dry-run':
        options.dryRun = true;
        break;
      case '-f':
      case '--force':
        options.force = true;
        break;
      case '--backup':
        options.backup = true;
        break;
      case '--no-backup':
        options.backup = false;
        break;
      case '--no-prune':
        options.prune = false;
        break;
      case '-g':
      case '--global':
        options.scope = 'global';
        break;
      case '-p':
      case '-l':
      case '--project':
      case '--local':
        options.scope = 'project';
        break;
      case '--json':
        options.json = true;
        break;
      case '--color':
        options.color = true;
        break;
      case '--no-color':
        options.color = false;
        break;
      case '-q':
      case '--quiet':
        options.quiet = true;
        break;
      default:
        throw new UsageError(`unknown option: ${arg}`);
    }
  }

  for (const positional of positionals) {
    if (!options.command) {
      const command = positional.toLowerCase();
      if (['update', 'upgrade', 'check', 'list', 'ls', 'installed'].includes(command)) {
        options.command = command === 'upgrade' ? 'update' : command === 'ls' || command === 'installed' ? 'list' : command;
        continue;
      }
      if (!options.dir) {
        options.dir = positional;
        continue;
      }
      throw new UsageError(`unexpected argument: ${positional}`);
    }
    throw new UsageError(`unexpected argument: ${positional}`);
  }

  if (!options.command) options.command = options.check ? 'check' : 'update';
  if (options.command === 'check') options.check = true;
  return options;
}

function printHelp(style) {
  const title = style('api-call-guardrail updater', 'bold');
  const usage = [
    `${title} ${UPDATER_VERSION}`,
    '',
    'Usage:',
    '  npx --allow-git=all -y github:Y-Chase/api-call-guardrail update [options]',
    '  npx --allow-git=all -y github:Y-Chase/api-call-guardrail check  [options]',
    '  npx --allow-git=all -y github:Y-Chase/api-call-guardrail list   [options]',
    '',
    'npm 11.6+ blocks git dependencies by default, so --allow-git=all is required;',
    'older npm versions accept and ignore it.',
    '',
    'Commands:',
    '  update (default)   Overwrite every installed copy that is older than GitHub',
    '  check              Report whether an update exists (exit 1 when one does)',
    '  list               Show the installed copies and their local versions',
    '',
    'Options:',
    '  -d, --dir <path>   Skill folder (or project root) to update; skips detection',
    '      --repo <o/r>   Source repository (default Y-Chase/api-call-guardrail)',
    '  -r, --ref <ref>    Branch, tag, or commit to install (default main)',
    '      --from <dir>   Read the new version from a local checkout instead of GitHub',
    '      --check        Never write; report the comparison result',
    '  -n, --dry-run      Show what would change without writing',
    '  -f, --force        Overwrite even when the remote is not newer (downgrade/drift)',
    '      --no-backup    Do not copy the old skill folder into the temp backup dir',
    '      --no-prune     Keep files that the new version no longer ships',
    '  -g, --global       Only global installs (~/.claude, ~/.copilot, ...)',
    '  -p, --project      Only project installs',
    '      --json         Machine-readable output',
    '      --no-color     Disable ANSI colors',
    '  -q, --quiet        Only print errors',
    '  -v, --version      Print the updater version',
    '  -h, --help         Print this help',
    '',
    'Exit codes: 0 ok · 1 update available or target skipped · 2 error · 3 no install found',
  ];
  console.log(usage.join('\n'));
}

function loadSkillState(dir) {
  const files = collectFolderFiles(dir);
  const { version, source } = versionFromFiles(files);
  return { files, version, versionSource: source, hash: hashSkillFiles(files) };
}

function decideAction({ localVersion, remoteVersion, sameContent, force }) {
  if (!remoteVersion) return sameContent ? 'up-to-date' : 'update';
  if (!localVersion) return sameContent ? 'up-to-date' : 'update';
  const comparison = compareVersions(remoteVersion, localVersion);
  if (comparison > 0) return 'update';
  if (comparison === 0) {
    if (sameContent) return 'up-to-date';
    return force ? 'update' : 'drift';
  }
  return force ? 'update' : 'local-newer';
}

function statusLabel(status) {
  switch (status) {
    case 'updated':
      return 'updated';
    case 'up-to-date':
      return 'up to date';
    case 'update':
      return 'update available';
    case 'would-update':
      return 'would update';
    case 'drift':
      return 'content drift';
    case 'local-newer':
      return 'local is newer';
    default:
      return status;
  }
}

function describeVersion(value) {
  return value || 'unversioned';
}

async function run(options) {
  const style = makeStyler(colorEnabled(options.color));
  const [owner, repository] = options.repo.split('/');
  if (!owner || !repository) throw new UsageError(`--repo must look like owner/repo, got: ${options.repo}`);

  if (!options.json && !options.quiet) {
    console.log(
      `${style('api-call-guardrail updater', 'bold')} ${style(UPDATER_VERSION, 'dim')}`
    );
  }

  const warn = (message) => {
    if (!options.quiet) console.error(style(`warning: ${message}`, 'yellow'));
  };

  const targets = detectTargets({
    skillName: SKILL_NAME,
    repo: options.repo,
    explicitDir: options.dir,
    scope: options.scope,
    warn,
  });

  if (targets.length === 0) {
    const message = `no installed ${SKILL_NAME} skill was found`;
    if (options.json) {
      console.log(JSON.stringify({ ok: false, error: 'not-found', message }, null, 2));
    } else if (!options.quiet) {
      console.error(style(`✖ ${message}`, 'red'));
      console.error('');
      console.error('  Install it first:');
      console.error(style(`    npx skills add https://github.com/${DEFAULT_REPO} --skill ${SKILL_NAME}`, 'cyan'));
      console.error('  Or point the updater at a specific folder, project, or global scope:');
      console.error(style(`    npx --allow-git=all -y github:${DEFAULT_REPO} update --dir <path-to-skill>`, 'cyan'));
      console.error(style(`    npx --allow-git=all -y github:${DEFAULT_REPO} update --global`, 'cyan'));
    }
    return EXIT.NOT_FOUND;
  }

  if (options.command === 'list') {
    const rows = targets.map((target) => {
      const state = loadSkillState(target.realDir);
      return {
        dir: target.realDir,
        scope: target.scope,
        origin: target.origin,
        version: state.version,
        versionSource: state.versionSource,
        aliases: target.aliases,
      };
    });
    if (options.json) {
      console.log(JSON.stringify({ ok: true, command: 'list', targets: rows }, null, 2));
      return EXIT.OK;
    }
    if (!options.quiet) {
      console.log('');
      for (const row of rows) {
        console.log(
          `  ${style(row.scope.padEnd(7), 'cyan')} ${row.dir}  ${style(describeVersion(row.version), 'bold')}`
        );
        if (row.aliases.length) {
          console.log(`          ${style(`also: ${row.aliases.join(', ')}`, 'dim')}`);
        }
      }
      console.log('');
    }
    return EXIT.OK;
  }

  const needCommit = targets.some((target) => target.lock && target.lock.editable);
  let source;
  try {
    source =
      options.from !== null
        ? loadLocalSource(options.from)
        : await loadRemoteSource({
            owner,
            repo: repository,
            ref: options.ref,
            skillPath: SKILL_PATH,
            withCommit: needCommit,
          });
  } catch (error) {
    if (options.json) {
      console.log(JSON.stringify({ ok: false, error: 'source', message: error.message }, null, 2));
    } else if (!options.quiet) {
      console.error(style(`✖ ${error.message}`, 'red'));
      console.error(
        style(
          '  Check the network/proxy, or pass --from <local-checkout> to update from a reviewed copy.',
          'dim'
        )
      );
    }
    return EXIT.ERROR;
  }

  const remoteState = {
    files: source.files,
    version: source.version,
    hash: hashSkillFiles(source.files),
    label: source.label,
    commit: source.commit,
  };

  if (!options.json && !options.quiet) {
    const commit = source.commit ? ` (${shortCommit(source.commit)})` : '';
    console.log(
      `${style('source', 'dim')}  ${source.label}${commit} · ${style(
        `remote skill ${describeVersion(source.version)}`,
        'bold'
      )}`
    );
    console.log('');
  }

  const results = [];
  let updated = 0;
  let current = 0;
  let skipped = 0;
  let failed = 0;
  let available = 0;

  for (const target of targets) {
    let local;
    try {
      local = loadSkillState(target.realDir);
    } catch (error) {
      failed += 1;
      results.push({
        dir: target.realDir,
        scope: target.scope,
        status: 'error',
        error: `cannot read installed skill: ${error.message}`,
      });
      continue;
    }

    const sameContent = local.hash === remoteState.hash;
    const action = decideAction({
      localVersion: local.version,
      remoteVersion: remoteState.version,
      sameContent,
      force: options.force,
    });

    const result = {
      dir: target.realDir,
      aliases: target.aliases,
      scope: target.scope,
      origin: target.origin,
      localVersion: local.version,
      remoteVersion: remoteState.version,
      sameContent,
      status: action,
      lock: target.lock
        ? { file: target.lock.file, key: target.lock.key, kind: target.lock.kind, editable: target.lock.editable }
        : null,
    };

    if (action === 'update') {
      if (options.check) {
        result.status = 'update';
        available += 1;
      } else if (options.dryRun) {
        result.status = 'would-update';
        available += 1;
      } else {
        try {
          const applied = applyUpdate({
            target,
            files: source.files,
            options: {
              backup: options.backup,
              prune: options.prune,
              commit: source.commit,
            },
          });
          result.status = 'updated';
          result.filesChanged = applied.writes;
          result.filesRemoved = applied.removals;
          result.bytes = applied.bytes;
          result.backup = applied.backup;
          result.computedHash = applied.computedHash;
          result.lockUpdated = applied.lockUpdated;
          updated += 1;
        } catch (error) {
          result.status = 'error';
          result.error = error.message;
          failed += 1;
        }
      }
    } else if (action === 'up-to-date') {
      result.status = 'up-to-date';
      current += 1;
    } else {
      skipped += 1;
    }

    results.push(result);
  }

  const summary = { updated, upToDate: current, skipped, updateAvailable: available, failed };

  if (options.json) {
    console.log(
      JSON.stringify(
        {
          ok: failed === 0,
          command: options.command,
          updater: UPDATER_VERSION,
          source: {
            label: source.label,
            ref: source.ref,
            commit: source.commit,
            version: source.version,
          },
          dryRun: options.dryRun,
          check: options.check,
          targets: results,
          summary,
        },
        null,
        2
      )
    );
    if (failed > 0) return EXIT.ERROR;
    if (options.check) return available > 0 ? EXIT.ATTENTION : EXIT.OK;
    return skipped > 0 ? EXIT.ATTENTION : EXIT.OK;
  }

  if (!options.quiet) {
    for (const result of results) {
      const scope = style(result.scope.padEnd(7), 'cyan');
      console.log(`${style('●', result.status === 'error' ? 'red' : 'green')} ${scope} ${result.dir}`);
      console.log(
        `  local ${style(describeVersion(result.localVersion), 'bold')}  ${
          result.remoteVersion && result.localVersion
            ? compareVersions(result.remoteVersion, result.localVersion) > 0
              ? style('→', 'green')
              : compareVersions(result.remoteVersion, result.localVersion) < 0
                ? style('←', 'yellow')
                : style('=', 'dim')
            : style('→', 'green')
        }  remote ${style(describeVersion(result.remoteVersion), 'bold')}  ·  ${style(
          statusLabel(result.status),
          statusColor(result.status)
        )}`);

      if (result.status === 'updated') {
        const parts = [`${result.filesChanged} file${result.filesChanged === 1 ? '' : 's'} written`];
        if (result.filesRemoved) parts.push(`${result.filesRemoved} removed`);
        parts.push(formatBytes(result.bytes));
        console.log(`  ${style(parts.join(' · '), 'dim')}`);
        if (result.backup) console.log(`  ${style(`backup ${result.backup}`, 'dim')}`);
        if (result.lockUpdated) {
          const lockName = path.basename(result.lockUpdated.file);
          if (result.lockUpdated.error) {
            console.log(`  ${style(`lock ${lockName}: ${result.lockUpdated.error}`, 'yellow')}`);
          } else {
            const commit = result.lockUpdated.commit
              ? `commit ${shortCommit(result.lockUpdated.commit)}, `
              : '';
            console.log(
              `  ${style(
                `lock ${lockName}: ${commit}computedHash ${result.lockUpdated.computedHash.slice(0, 12)}…`,
                'dim'
              )}`
            );
          }
        }
      } else if (result.status === 'would-update') {
        console.log(`  ${style('dry run: nothing was written', 'dim')}`);
      } else if (result.status === 'drift') {
        console.log(
          `  ${style('same version, different content (upstream change without a bump, or local edits)', 'yellow')}`
        );
        console.log(`  ${style('rerun with --force to overwrite this copy', 'dim')}`);
      } else if (result.status === 'local-newer') {
        console.log(`  ${style('installed copy is newer than the source; rerun with --force to downgrade', 'dim')}`);
      } else if (result.status === 'error') {
        console.log(`  ${style(result.error, 'red')}`);
      }
      if (result.aliases && result.aliases.length) {
        console.log(`  ${style(`linked from ${result.aliases.join(', ')}`, 'dim')}`);
      }
      console.log('');
    }

    const tally = [];
    if (updated) tally.push(`${updated} updated`);
    if (current) tally.push(`${current} up to date`);
    if (available) tally.push(`${available} update available`);
    if (skipped) tally.push(`${skipped} skipped`);
    if (failed) tally.push(`${failed} failed`);
    console.log(tally.join(' · ') || 'nothing to do');
    if (updated) {
      console.log('');
      console.log(
        style('Reload your coding agent (or the IDE window) so it picks up the new skill files.', 'dim')
      );
    }
    console.log('');
  }

  if (failed > 0) return EXIT.ERROR;
  if (options.check) return available > 0 ? EXIT.ATTENTION : EXIT.OK;
  return skipped > 0 ? EXIT.ATTENTION : EXIT.OK;
}

function statusColor(status) {
  if (status === 'updated' || status === 'up-to-date') return 'green';
  if (status === 'error') return 'red';
  return 'yellow';
}

async function main() {
  let options;
  try {
    options = parseArgs(process.argv.slice(2));
  } catch (error) {
    console.error(`api-call-guardrail: ${error.message}`);
    console.error('Run with --help for usage.');
    return EXIT.ERROR;
  }

  if (options.help) {
    printHelp(makeStyler(colorEnabled(options.color)));
    return EXIT.OK;
  }
  if (options.version) {
    console.log(UPDATER_VERSION);
    return EXIT.OK;
  }

  try {
    return await run(options);
  } catch (error) {
    if (error instanceof UsageError) {
      console.error(`api-call-guardrail: ${error.message}`);
      console.error('Run with --help for usage.');
    } else {
      console.error(`api-call-guardrail: ${error.message}`);
      if (process.env.DEBUG) console.error(error.stack);
    }
    return EXIT.ERROR;
  }
}

process.exitCode = await main();
