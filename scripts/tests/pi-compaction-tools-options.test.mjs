#!/usr/bin/env node
// Hermetic tests for scripts/tests/pi-compaction-tools.test.mjs CLI/env binary
// resolution, wrapper compatibility, and skipping absent new Codex models on
// supported older Pi catalogs. Uses a temp fake Pi package; no real Pi or
// network required.
import assert from 'node:assert/strict';
import { spawnSync } from 'node:child_process';
import { chmodSync, mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';

const root = join(dirname(fileURLToPath(import.meta.url)), '../..');
const target = join(root, 'scripts/tests/pi-compaction-tools.test.mjs');
const work = mkdtempSync(join(tmpdir(), 'pi-compaction-tools-options-'));
let failed = 0;

const test = (name, fn) => {
  try {
    fn();
    console.log(`ok   ${name}`);
  } catch (error) {
    failed++;
    console.log(`FAIL ${name}\n       ${String(error.stack || error).split('\n').join('\n       ')}`);
  }
};

function makeFakePi(baseDir, { bundled = true, models = ['gpt-6.1-sol'] } = {}) {
  const pkgDir = join(baseDir, 'lib/node_modules/@earendil-works/pi-coding-agent');
  const cliRel = bundled ? 'dist/bundle/cli.js' : 'dist/cli.js';
  const cliPath = join(pkgDir, cliRel);
  const binPath = join(baseDir, 'bin/pi');
  mkdirSync(dirname(cliPath), { recursive: true });
  mkdirSync(dirname(binPath), { recursive: true });
  mkdirSync(join(pkgDir, 'node_modules/jiti/lib'), { recursive: true });
  mkdirSync(join(pkgDir, 'node_modules/@earendil-works/pi-ai/dist'), { recursive: true });
  mkdirSync(join(pkgDir, 'node_modules/@earendil-works/pi-tui/dist'), { recursive: true });

  writeFileSync(join(pkgDir, 'package.json'), JSON.stringify({ name: '@earendil-works/pi-coding-agent', version: '1.6.0' }));
  writeFileSync(cliPath, '#!/bin/sh\necho "must not execute pi" >&2; exit 99\n');
  chmodSync(cliPath, 0o755);
  symlinkSync(`../lib/node_modules/@earendil-works/pi-coding-agent/${cliRel}`, binPath);

  writeFileSync(join(pkgDir, 'node_modules/@earendil-works/pi-ai/dist/index.js'), 'export {};\n');
  writeFileSync(join(pkgDir, 'node_modules/@earendil-works/pi-tui/dist/index.js'), 'export {};\n');
  writeFileSync(join(pkgDir, 'node_modules/jiti/lib/jiti.mjs'), `
import { pathToFileURL } from 'node:url';
export function createJiti() {
  return {
    async import(file) {
      const mod = await import(pathToFileURL(file).href);
      return mod.default;
    },
  };
}
`);
  writeFileSync(join(pkgDir, 'dist/index.js'), `
const CATALOG = ${JSON.stringify(models)};

export class ModelRuntime {
  static async create() { return new ModelRuntime(); }
  registerProvider() {}
  getModel(provider, id) {
    if (provider === 'openai-codex' && CATALOG.includes(id)) {
      return { provider, api: 'openai-codex-responses', id };
    }
    return undefined;
  }
}

export class SessionManager {
  constructor(entries = []) { this._entries = [...entries]; }
  static inMemory(_cwd, _id, entries = []) { return new SessionManager(entries); }
  appendMessage(message) {
    const id = 'm' + (this._entries.length + 1);
    this._entries.push({ type: 'message', id, message });
    return id;
  }
  appendCustomEntry(customType, data) {
    this._entries.push({ type: 'custom', id: 'c' + (this._entries.length + 1), customType, data });
  }
  appendCompaction(summary, firstKept, tokensBefore, details, fromHook) {
    this._entries.push({ type: 'compaction', id: 'k' + (this._entries.length + 1), summary, firstKept, tokensBefore, details, fromHook });
  }
  getEntries() { return [...this._entries]; }
  getBranch() { return [...this._entries]; }
}

export class SettingsManager {
  static inMemory(settings) { return settings; }
}

export function createCodemodeExtension() {
  return () => {};
}

export class DefaultResourceLoader {
  constructor(options) { this.options = options; }
  async reload() {}
  getExtensions() { return { errors: [] }; }
}

export async function createAgentSession({ model, resourceLoader, sessionManager }) {
  const handlers = [];
  const api = {
    on(event, fn) { if (event === 'before_provider_request') handlers.push(fn); },
  };
  for (const factory of resourceLoader.options.extensionFactories) factory(api);
  const messages = [];
  const session = {
    messages,
    async bindExtensions() {},
    async reload() {},
    async prompt(text) {
      const branch = sessionManager.getBranch();
      const checkpoint = branch.find(e => e.type === 'compaction' || e.type === 'custom');
      const payload = {
        model: model.id,
        tools: [
          { name: 'read', type: 'function' },
          { name: 'bash', type: 'function' },
          { name: 'codemode', type: 'custom' },
        ],
        input: [
          ...(checkpoint ? [{ type: 'compaction', encrypted_content: 'synthetic-checkpoint' }] : []),
          { role: 'user', content: [{ type: 'input_text', text }] },
        ],
      };
      let aborted = false;
      const ctx = { abort() { aborted = true; }, model, sessionManager };
      for (const fn of handlers) {
        try { await fn({ payload }, ctx); } catch (err) {
          if (aborted) break;
          throw err;
        }
      }
      messages.push({ role: 'assistant', stopReason: aborted ? 'aborted' : 'stop' });
    },
    dispose() {},
  };
  return { session };
}
`);
  return { pkgDir, cliPath, binPath };
}

function makeWrapper(dir) {
  mkdirSync(dir, { recursive: true });
  const wrapperPath = join(dir, 'pi');
  writeFileSync(wrapperPath, '#!/bin/sh\necho "wrapper must not run" >&2; exit 98\n');
  chmodSync(wrapperPath, 0o755);
  return wrapperPath;
}

const fakeExt = join(work, 'fake-compaction-ext.mjs');
writeFileSync(fakeExt, 'export default function () {}\n');

const run = (args, env = {}) => {
  const merged = {
    PATH: '',
    HOME: join(work, 'home'),
    PI_COMPACTION_EXTENSION: fakeExt,
    ...env,
  };
  for (const [k, v] of Object.entries(merged)) {
    if (v === undefined) delete merged[k];
  }
  return spawnSync(process.execPath, [target, ...args], { env: merged, encoding: 'utf8' });
};

try {
  const olderPi = makeFakePi(join(work, 'older-pi'), { bundled: true, models: ['gpt-6.1-sol'] });
  const currentPi = makeFakePi(join(work, 'current-pi'), { bundled: false, models: ['gpt-6.1-sol', 'gpt-6.2-sol', 'gpt-6.3-astra'] });
  const missingBaselinePi = makeFakePi(join(work, 'no-baseline-pi'), { bundled: true, models: ['gpt-6.3-astra'] });
  const wrapperDir = join(work, 'wrapper-bin');
  const wrapperPath = makeWrapper(wrapperDir);

  test('--help prints usage and exits 0', () => {
    const res = run(['--help']);
    assert.equal(res.status, 0, res.stderr);
    assert.match(res.stdout, /--pi-bin/);
    assert.match(res.stdout, /PI_BIN/);
  });

  test('unknown option and missing --pi-bin value exit 2', () => {
    assert.equal(run(['--bogus']).status, 2);
    assert.equal(run(['--pi-bin']).status, 2);
    assert.equal(run(['--pi-bin=']).status, 2);
  });

  test('missing pi on PATH skips cleanly (exit 0)', () => {
    const res = run([], { PATH: '/nonexistent-dir' });
    assert.equal(res.status, 0, res.stderr);
    assert.match(res.stdout, /SKIP pi-compaction-tools: needs an installed Pi CLI/);
  });

  test('explicit --pi-bin or PI_BIN that does not exist fails (exit 1)', () => {
    const r1 = run(['--pi-bin', join(work, 'missing-pi')]);
    assert.equal(r1.status, 1);
    assert.match(r1.stderr, /--pi-bin does not exist/);

    const r2 = run([], { PI_BIN: join(work, 'missing-pi') });
    assert.equal(r2.status, 1);
    assert.match(r2.stderr, /PI_BIN does not exist/);

    const r3 = run([], { PI_BIN: '' });
    assert.equal(r3.status, 1);
    assert.match(r3.stderr, /PI_BIN does not exist/);
  });

  test('explicit --pi-bin or PI_BIN pointing to a wrapper script fails (exit 1)', () => {
    const r1 = run(['--pi-bin', wrapperPath]);
    assert.equal(r1.status, 1);
    assert.match(r1.stderr, /does not resolve to an npm @earendil-works\/pi-coding-agent binary/);

    const r2 = run([], { PI_BIN: wrapperPath });
    assert.equal(r2.status, 1);
    assert.match(r2.stderr, /does not resolve to an npm @earendil-works\/pi-coding-agent binary/);
  });

  test('wrapper-only PATH fails clearly with --pi-bin / PI_BIN guidance', () => {
    const res = run([], { PATH: wrapperDir });
    assert.equal(res.status, 1);
    assert.match(res.stderr, /wrapper\?/);
    assert.match(res.stderr, /--pi-bin/);
    assert.match(res.stderr, /PI_BIN/);
  });

  test('wrapper ahead of npm Pi on PATH resolves past the wrapper automatically', () => {
    const res = run([], { PATH: `${wrapperDir}:${dirname(olderPi.binPath)}` });
    assert.equal(res.status, 0, res.stdout + res.stderr);
    assert.match(res.stdout, /PASS: gpt-6\.1-sol, legacy checkpoint, resume/);
  });

  test('--pi-bin with resolved dist/bundle/cli.js skips absent new models on supported older Pi', () => {
    const res = run(['--pi-bin', olderPi.cliPath], { PATH: wrapperDir });
    assert.equal(res.status, 0, res.stdout + res.stderr);
    const passes = res.stdout.split('\n').filter(line => line.startsWith('PASS:'));
    assert.equal(passes.length, 4, res.stdout);
    assert.match(res.stdout, /SKIP: openai-codex\/gpt-6\.2-sol is not in the installed Pi catalog/);
    assert.match(res.stdout, /SKIP: openai-codex\/gpt-6\.3-astra is not in the installed Pi catalog/);
  });

  test('--pi-bin= and PI_BIN with resolved dist/cli.js cover gpt-6.1-sol, gpt-6.2-sol, and gpt-6.3-astra', () => {
    for (const [args, env] of [
      [[`--pi-bin=${currentPi.cliPath}`], { PATH: wrapperDir, PI_BIN: wrapperPath }],
      [[], { PATH: wrapperDir, PI_BIN: currentPi.cliPath }],
    ]) {
      const res = run(args, env);
      assert.equal(res.status, 0, res.stdout + res.stderr);
      const passes = res.stdout.split('\n').filter(line => line.startsWith('PASS:'));
      assert.equal(passes.length, 12, res.stdout);
      assert.match(res.stdout, /PASS: gpt-6\.1-sol, Pi compaction entry, reload/);
      assert.match(res.stdout, /PASS: gpt-6\.2-sol, Pi compaction entry, reload/);
      assert.match(res.stdout, /PASS: gpt-6\.3-astra, Pi compaction entry, reload/);
      assert.doesNotMatch(res.stdout, /SKIP:/);
    }
  });

  test('missing required baseline model (gpt-6.1-sol) still fails', () => {
    const res = run(['--pi-bin', missingBaselinePi.cliPath]);
    assert.equal(res.status, 1);
    assert.match(res.stderr, /gpt-6\.1-sol/);
  });
} finally {
  rmSync(work, { recursive: true, force: true });
}

console.log(failed ? `pi-compaction-tools-options: ${failed} failed` : 'pi-compaction-tools-options: all passed');
process.exit(failed ? 1 : 0);
