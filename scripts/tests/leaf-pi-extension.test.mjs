#!/usr/bin/env node
// templates/leaf/leaf-review-tools.ts: when Leaf's review tools are registered,
// and that they stay what upstream defines. Loads the template with Node's type
// stripping against stub Pi modules and a stub `pi`; no Pi runtime or network.
// When the Pi CLI is installed it also loads the template with Pi's real modules.
// Optional: LEAF_UPSTREAM_PI_EXTENSION=/path/to/leaf-margin.ts compares the tool
// definitions with Leaf's own extension.
import assert from 'node:assert/strict';
import { execFileSync } from 'node:child_process';
import { copyFileSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync, writeFileSync } from 'node:fs';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { dirname, join } from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';

if (!process.features?.typescript) {
  console.log('SKIP leaf-pi-extension: needs a Node with TypeScript type stripping (22.18+)');
  process.exit(0);
}

const root = join(dirname(fileURLToPath(import.meta.url)), '../..');
const template = join(root, 'templates/leaf/leaf-review-tools.ts');
const work = mkdtempSync(join(tmpdir(), 'leaf-pi-extension-'));
let failed = 0;
const test = async (name, fn) => {
  try { await fn(); console.log(`ok   ${name}`); }
  catch (error) { failed++; console.log(`FAIL ${name}\n       ${String(error.stack || error).split('\n').join('\n       ')}`); }
};

// Stub packages beside a copy of the template, so its bare imports resolve.
const stubPackage = (name, source) => {
  const dir = join(work, 'node_modules', name);
  mkdirSync(dir, { recursive: true });
  writeFileSync(join(dir, 'package.json'), JSON.stringify({ name, type: 'module', exports: './index.js' }));
  writeFileSync(join(dir, 'index.js'), source);
};
stubPackage('typebox', `export const Type = {
  Object: (properties) => ({ kind: 'Object', properties }),
  String: (options) => ({ kind: 'String', ...options }),
  Optional: (schema) => ({ kind: 'Optional', schema }),
};\n`);
stubPackage('@earendil-works/pi-coding-agent', 'export const defineTool = (tool) => tool;\n');
copyFileSync(template, join(work, 'leaf-review-tools.ts'));
const mod = await import(pathToFileURL(join(work, 'leaf-review-tools.ts')).href);

// A stub `pi` for one extension instance. `carried` are tools already in the
// runtime (from an earlier instance or another extension).
function fakePi(carried = []) {
  const handlers = {}, registered = [], execs = [];
  const pi = {
    on: (event, fn) => { handlers[event] = fn; },
    registerTool: (tool) => { registered.push(tool); },
    getAllTools: () => [...carried, ...registered].map((tool) => ({ name: tool.name })),
    exec: async (command, args, options) => { execs.push({ command, args, options }); return { stdout: 'approved', stderr: '', code: 0 }; },
  };
  mod.default(pi);
  return { pi, handlers, registered, execs, start: (mode, reason = 'startup') => handlers.session_start({ reason }, { mode }) };
}
const withEnv = async (env, fn) => {
  const saved = {};
  for (const key of ['REX_BLOCK', 'TMUX', 'HERDR_ENV', 'HOME']) { saved[key] = process.env[key]; delete process.env[key]; }
  Object.assign(process.env, env);
  try { return await fn(); }
  finally { for (const [key, value] of Object.entries(saved)) { if (value === undefined) delete process.env[key]; else process.env[key] = value; } }
};
const names = (tools) => tools.map((tool) => tool.name);

try {
  await test('reviewToolsWanted: only the TUI, and only inside Rex, tmux or Herdr', () => {
    const terminals = [{ REX_BLOCK: 'block:1' }, { TMUX: '/tmp/tmux-1/default,1,0' }, { HERDR_ENV: '1' }];
    for (const env of terminals) {
      assert.equal(mod.reviewToolsWanted('tui', env), true, JSON.stringify(env));
      for (const mode of ['print', 'json', 'rpc', undefined]) {
        assert.equal(mod.reviewToolsWanted(mode, env), false, `${mode} ${JSON.stringify(env)}`);
      }
    }
    for (const env of [{}, { HERDR_ENV: '0' }, { HERDR_ENV: '' }, { REX_BLOCK: '' }, { TMUX: '' }]) {
      assert.equal(mod.reviewToolsWanted('tui', env), false, JSON.stringify(env));
    }
  });

  await test('registers nothing at load; registers both tools in a TUI session inside Rex', () => withEnv({ REX_BLOCK: 'block:1' }, async () => {
    const s = fakePi();
    assert.deepEqual(s.registered, [], 'nothing before session_start');
    await s.start('tui');
    assert.deepEqual(names(s.registered), ['leaf_review_plan', 'leaf_review_changes']);
  }));

  await test('a subagent or script started from a Rex pane (print/json/rpc) never gets the tools', () => withEnv({ REX_BLOCK: 'block:1', TMUX: 'x', HERDR_ENV: '1' }, async () => {
    for (const mode of ['print', 'json', 'rpc']) {
      const s = fakePi();
      await s.start(mode);
      assert.deepEqual(s.registered, [], mode);
    }
  }));

  await test('a TUI outside Rex, tmux and Herdr gets no tools', () => withEnv({}, async () => {
    const s = fakePi();
    await s.start('tui');
    assert.deepEqual(s.registered, []);
  }));

  await test('never registers twice: repeated session_start, /new, /resume, /reload', () => withEnv({ TMUX: 'x' }, async () => {
    const first = fakePi();
    await first.start('tui');
    await first.start('tui', 'new');
    assert.equal(first.registered.length, 2, 'same instance');
    for (const reason of ['new', 'resume', 'reload', 'fork']) {
      const carried = fakePi(first.registered);  // tools still in the runtime
      await carried.start('tui', reason);
      assert.deepEqual(carried.registered, [], `${reason} with the tools still present`);
      const fresh = fakePi();  // the runtime dropped the old instance's tools
      await fresh.start('tui', reason);
      assert.equal(fresh.registered.length, 2, `${reason} in a fresh runtime`);
    }
  }));

  await test("stays out when Leaf's own leaf-margin.ts already registered the tools", () => withEnv({ HERDR_ENV: '1' }, async () => {
    const s = fakePi([{ name: 'leaf_review_plan' }]);
    await s.start('tui');
    assert.deepEqual(s.registered, []);
  }));

  await test('tool definitions match upstream leaf-margin.ts', () => withEnv({ REX_BLOCK: 'b' }, async () => {
    const s = fakePi();
    await s.start('tui');
    const [plan, changes] = s.registered;
    assert.equal(plan.name, 'leaf_review_plan');
    assert.equal(plan.label, 'Review plan in leaf');
    assert.equal(plan.description,
      "Show a Markdown plan file to the person for review in leaf, and wait for their verdict. " +
      "Write the plan to a file first. The result is their review: approved, approved with notes, " +
      "or changes requested with numbered items to address. Don't start implementing a plan " +
      "until it's approved.");
    assert.deepEqual(plan.parameters, { kind: 'Object', properties: {
      path: { kind: 'String', description: 'Path to the Markdown plan file' } } });
    assert.equal(changes.name, 'leaf_review_changes');
    assert.equal(changes.label, 'Review changes in leaf');
    assert.equal(changes.description,
      "Show your code changes to the person for review in leaf, file by file, and wait for their " +
      "verdict. The result is their review: approved, approved with notes, or changes requested " +
      "with numbered items grouped by file.");
    assert.deepEqual(changes.parameters, { kind: 'Object', properties: { source: { kind: 'Optional', schema: {
      kind: 'String',
      description: 'What to review: empty for unstaged changes, or --staged, --branch, a range such as main...HEAD, or a pull request link',
    } } } });
  }));

  await test('tools run ~/.local/bin/leaf from HOME at call time, with --wait', () => withEnv({ REX_BLOCK: 'b' }, async () => {
    const s = fakePi();
    await s.start('tui');
    process.env.HOME = '/home/someone';
    const signal = new AbortController().signal;
    const result = await s.registered[0].execute('id', { path: 'plan.md' }, signal);
    assert.deepEqual(s.execs[0], { command: '/home/someone/.local/bin/leaf', args: ['plan', 'plan.md', '--wait'], options: { signal } });
    assert.deepEqual(result, { content: [{ type: 'text', text: 'approved' }], details: { code: 0 }, isError: false });
    process.env.HOME = '/Users/other';
    await s.registered[1].execute('id', { source: `--staged "a b" it's-a.patch` });
    assert.deepEqual(s.execs[1].command, '/Users/other/.local/bin/leaf');
    assert.deepEqual(s.execs[1].args, ['review', '--staged', 'a b', "it's-a.patch", '--wait']);
  }));

  await test('the template bakes in no home directory or upstream placeholder', () => {
    const text = readFileSync(template, 'utf8');
    assert.doesNotMatch(text, /__LEAF__|["'`](\/Users\/|\/home\/|\/root\/|~\/)/);
    assert.match(text, /Copyright \(c\) 2026 Deepanshu Mishra/);
  });

  // With Pi installed: the template loads with Pi's real modules (jiti, as Pi
  // loads extensions), and optionally its definitions equal upstream's.
  let piPath = '';
  try { piPath = execFileSync('which', ['pi'], { encoding: 'utf8', stdio: ['ignore', 'pipe', 'ignore'] }).trim(); } catch {}
  if (!piPath) {
    console.log('SKIP real-Pi load: pi not on PATH');
  } else {
    await test("loads with the installed Pi's modules and defines the same tools as upstream", () => withEnv({ REX_BLOCK: 'b' }, async () => {
      let piRoot = dirname(dirname(realpathSync(piPath)));
      if (piRoot.endsWith('/dist')) piRoot = dirname(piRoot);
      const { createJiti } = await import(pathToFileURL(join(piRoot, 'node_modules/jiti/lib/jiti.mjs')).href);
      const piRequire = createRequire(join(piRoot, 'package.json'));
      // The aliases Pi's extension loader uses (dist/core/extensions/loader.js).
      const jiti = createJiti(import.meta.url, { moduleCache: false, alias: {
        '@earendil-works/pi-coding-agent': join(piRoot, 'dist/index.js'),
        '@earendil-works/pi-ai': join(piRoot, 'dist/core/extensions/pi-ai-extension-view.js'),
        typebox: piRequire.resolve('typebox'),
      } });
      const tools = async (path) => {
        const registered = [];
        const factory = await jiti.import(path, { default: true });
        const handlers = {};
        factory({ on: (e, fn) => { handlers[e] = fn; }, registerTool: (t) => registered.push(t), getAllTools: () => [] });
        await handlers.session_start?.({ reason: 'startup' }, { mode: 'tui' });
        return JSON.parse(JSON.stringify(registered.map(({ name, label, description, parameters }) => ({ name, label, description, parameters }))));
      };
      const ours = await tools(template);
      assert.deepEqual(ours.map((t) => t.name), ['leaf_review_plan', 'leaf_review_changes']);
      const upstream = process.env.LEAF_UPSTREAM_PI_EXTENSION;
      if (upstream) {
        const copy = join(work, 'leaf-margin.ts');
        writeFileSync(copy, readFileSync(upstream, 'utf8').replace('__LEAF__', '/x/leaf'));
        assert.deepEqual(ours, await tools(copy));
        console.log('     (compared with LEAF_UPSTREAM_PI_EXTENSION)');
      }
    }));
  }
} finally {
  rmSync(work, { recursive: true, force: true });
}
console.log(failed ? `leaf-pi-extension: ${failed} failed` : 'leaf-pi-extension: all passed');
process.exit(failed ? 1 : 0);
