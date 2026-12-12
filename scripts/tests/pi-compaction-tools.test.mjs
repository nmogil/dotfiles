#!/usr/bin/env node
// Local integration regression for Pi's native-compaction extension. No real
// credentials, MCP connections, or provider requests; capture the final payload
// through Pi's extension seam and stop before its transport sends anything.
// Optional:
//   --pi-bin <path> / PI_BIN=<path>          explicit Pi CLI binary (or resolved cli.js)
//   PI_COMPACTION_EXTENSION=/path/to/index.ts  check another extension release
import assert from 'node:assert/strict';
import { accessSync, constants, existsSync, mkdtempSync, readFileSync, realpathSync, rmSync, statSync } from 'node:fs';
import { tmpdir } from 'node:os';
import { delimiter, dirname, join } from 'node:path';
import { pathToFileURL } from 'node:url';

const USAGE = `usage: node scripts/tests/pi-compaction-tools.test.mjs [--pi-bin <path>]
  --pi-bin <path>  explicit Pi CLI binary or resolved cli.js path (overrides PI_BIN and PATH)
  Env: PI_BIN, PI_COMPACTION_EXTENSION, PI_CODING_AGENT_DIR`;

let cliPiBin;
const argv = process.argv.slice(2);
for (let i = 0; i < argv.length; i++) {
  const arg = argv[i];
  if (arg === '-h' || arg === '--help') {
    console.log(USAGE);
    process.exit(0);
  } else if (arg === '--pi-bin') {
    if (i + 1 >= argv.length || !argv[i + 1]) {
      console.error(`FAIL pi-compaction-tools: --pi-bin requires a path\n${USAGE}`);
      process.exit(2);
    }
    cliPiBin = argv[++i];
  } else if (arg.startsWith('--pi-bin=')) {
    cliPiBin = arg.slice('--pi-bin='.length);
    if (!cliPiBin) {
      console.error(`FAIL pi-compaction-tools: --pi-bin requires a path\n${USAGE}`);
      process.exit(2);
    }
  } else {
    console.error(`FAIL pi-compaction-tools: unknown option (${arg})\n${USAGE}`);
    process.exit(2);
  }
}

// An explicitly requested extension that is missing is a failure, not a skip.
const explicitExtension = process.env.PI_COMPACTION_EXTENSION;
if (explicitExtension !== undefined && !existsSync(explicitExtension)) {
  console.error(`FAIL pi-compaction-tools: PI_COMPACTION_EXTENSION does not exist (${explicitExtension})`);
  process.exit(1);
}

const PI_PACKAGE = '@earendil-works/pi-coding-agent';

function resolvePiRoot(candidatePath) {
  let executable;
  try {
    executable = realpathSync(candidatePath);
    if (!statSync(executable).isFile()) return null;
  } catch {
    return null;
  }
  let root = dirname(dirname(executable));
  if (root.endsWith('/dist') || root.endsWith('\\dist')) root = dirname(root); // Bundled npm executable.
  const pkgPath = join(root, 'package.json');
  const indexPath = join(root, 'dist/index.js');
  if (!existsSync(pkgPath) || !existsSync(indexPath)) return null;
  try {
    const pkg = JSON.parse(readFileSync(pkgPath, 'utf8'));
    if (pkg?.name !== PI_PACKAGE) return null;
  } catch {
    return null;
  }
  const jitiPath = [
    join(root, 'node_modules/jiti/lib/jiti.mjs'),
    join(dirname(dirname(root)), 'jiti/lib/jiti.mjs'),
  ].find(existsSync);
  if (!jitiPath) return null;
  return { executable, root, jitiPath };
}

function findPiOnPath() {
  const seen = new Set();
  const found = [];
  for (const dir of (process.env.PATH ?? '').split(delimiter)) {
    if (!dir) continue;
    const candidate = join(dir, 'pi');
    if (seen.has(candidate)) continue;
    seen.add(candidate);
    try {
      if (!statSync(candidate).isFile()) continue;
      accessSync(candidate, constants.X_OK);
      found.push(candidate);
    } catch {}
  }
  return found;
}

const explicitPiSource = cliPiBin !== undefined ? '--pi-bin' : (process.env.PI_BIN !== undefined ? 'PI_BIN' : null);
const explicitPiBin = cliPiBin !== undefined ? cliPiBin : process.env.PI_BIN;

let piInstall = null;
if (explicitPiSource !== null) {
  if (!explicitPiBin || !existsSync(explicitPiBin)) {
    console.error(`FAIL pi-compaction-tools: ${explicitPiSource} does not exist (${explicitPiBin})`);
    process.exit(1);
  }
  piInstall = resolvePiRoot(explicitPiBin);
  if (!piInstall) {
    console.error(`FAIL pi-compaction-tools: ${explicitPiSource} does not resolve to an npm ${PI_PACKAGE} binary (${explicitPiBin})`);
    process.exit(1);
  }
} else {
  const onPath = findPiOnPath();
  if (onPath.length === 0) {
    console.log('SKIP pi-compaction-tools: needs an installed Pi CLI (pi not on PATH)');
    process.exit(0);
  }
  for (const candidate of onPath) {
    piInstall = resolvePiRoot(candidate);
    if (piInstall) break;
  }
  if (!piInstall) {
    console.error(`FAIL pi-compaction-tools: pi on PATH (${onPath.join(', ')}) does not resolve to an npm ${PI_PACKAGE} binary (wrapper?); pass --pi-bin <path> or PI_BIN=<path> with the resolved binary path`);
    process.exit(1);
  }
}

const { root, jitiPath } = piInstall;
const moduleAt = path => pathToFileURL(join(root, path)).href;
const packageEntry = (pkg, subpath) => {
  for (const base of [join(root, 'node_modules'), dirname(dirname(root))]) {
    const candidate = join(base, pkg, subpath);
    if (existsSync(candidate)) return candidate;
  }
  return join(root, 'node_modules', pkg, subpath);
};
const { createJiti } = await import(pathToFileURL(jitiPath).href);
const { createAgentSession, createCodemodeExtension, DefaultResourceLoader, ModelRuntime, SessionManager, SettingsManager } = await import(moduleAt('dist/index.js'));
const jiti = createJiti(import.meta.url, { alias: {
  '@earendil-works/pi-coding-agent': join(root, 'dist/index.js'),
  '@earendil-works/pi-ai': packageEntry('@earendil-works/pi-ai', 'dist/index.js'),
  '@earendil-works/pi-tui': packageEntry('@earendil-works/pi-tui', 'dist/index.js'),
}});
const agentDir = process.env.PI_CODING_AGENT_DIR ?? join(process.env.HOME, '.pi/agent');
const extensionPath = explicitExtension ?? join(agentDir, 'npm/node_modules/@ogulcancelik/pi-codex-compaction/index.ts');
if (!existsSync(extensionPath)) {
  console.log(`SKIP pi-compaction-tools: Codex compaction extension not installed (${extensionPath})`);
  process.exit(0);
}
const extension = await jiti.import(extensionPath, { default: true });
const cwd = mkdtempSync(join(tmpdir(), 'pi-compaction-tools-'));
const stop = 'TEST_STOP_BEFORE_NETWORK';

// Baseline Codex model is required on all supported Pi versions; newer models
// are tested whenever present in the installed Pi catalog and skipped when
// absent on supported older Pi releases.
const CODEX_MODELS = [
  { provider: 'openai-codex', id: 'gpt-6.1-sol', required: true },
  { provider: 'openai-codex', id: 'gpt-6.2-sol', required: false },
  { provider: 'openai-codex', id: 'gpt-6.3-astra', required: false },
];

try {
  const runtime = await ModelRuntime.create({ authPath: join(cwd, 'auth.json'), modelsPath: null, modelsStorePath: join(cwd, 'models-store.json'), refreshOnCreate: false });
  // Fabricated token and loopback endpoint: no real auth files are opened, and a
  // broken capture hook cannot accidentally send a request to an external host.
  const token = 'test.' + Buffer.from(JSON.stringify({ 'https://api.openai.com/auth': { chatgpt_account_id: 'test-account' } })).toString('base64url') + '.test';
  runtime.registerProvider('openai-codex', { apiKey: token, baseUrl: 'http://127.0.0.1:9' });

  for (const spec of CODEX_MODELS) {
    const model = runtime.getModel(spec.provider, spec.id);
    if (!model) {
      if (spec.required) {
        assert.ok(model, `This check requires the reviewed Codex model (${spec.provider}/${spec.id}) in the installed Pi catalog.`);
      }
      console.log(`SKIP: ${spec.provider}/${spec.id} is not in the installed Pi catalog (supported older Pi).`);
      continue;
    }

    const manager = SessionManager.inMemory(cwd);
    manager.appendMessage({ role: 'user', content: [{ type: 'text', text: 'Synthetic history before compaction.' }], timestamp: 1 });
    manager.appendCustomEntry('openai-codex-native-compaction', {
      kind: 'openai-codex-native-compaction', version: 1,
      modelKey: `${model.provider}:${model.api}:${model.id}`,
      replacementHistory: [{ type: 'compaction', encrypted_content: 'synthetic-checkpoint' }],
    });
    const entries = manager.getEntries();
    const modernManager = SessionManager.inMemory(cwd);
    const firstKept = modernManager.appendMessage({ role: 'user', content: [{ type: 'text', text: 'Synthetic retained history.' }], timestamp: 1 });
    modernManager.appendCompaction('OpenAI Codex native compaction checkpoint (synthetic).', firstKept, 450000, entries.at(-1).data, true);
    const modernEntries = modernManager.getEntries();

    // Fresh sessions cover both old custom-entry recovery and current Pi-owned
    // compaction entries, with and without a hot reload before the next request.
    for (let pass = 0; pass < 4; pass++) {
      const format = pass < 2 ? 'legacy checkpoint' : 'Pi compaction entry';
      let captured;
      const settingsManager = SettingsManager.inMemory({ packages: [], compaction: { enabled: false }, retry: { enabled: false }, defaultTools: ['read', 'bash', 'codemode'] });
      const resourceLoader = new DefaultResourceLoader({ cwd, agentDir: cwd, settingsManager,
        noExtensions: true, noSkills: true, noPromptTemplates: true, noThemes: true,
        agentsFilesOverride: () => ({ agentsFiles: [] }),
        extensionFactories: [createCodemodeExtension({ mode: 'on' }), extension, pi => {
          pi.on('before_provider_request', (event, ctx) => {
            captured = structuredClone(event.payload);
            ctx.abort();
            throw new Error(stop);
          });
        }],
      });
      await resourceLoader.reload();
      assert.deepEqual(resourceLoader.getExtensions().errors, []);
      const { session } = await createAgentSession({ cwd, agentDir: cwd, modelRuntime: runtime, model, resourceLoader, settingsManager,
        sessionManager: SessionManager.inMemory(cwd, undefined, pass < 2 ? entries : modernEntries) });
      try {
        await session.bindExtensions({});
        if (pass % 2 === 1) await session.reload();
        await session.prompt('Read-only maintenance check. Do not run project work.');
        assert.ok(captured, 'Final provider payload must reach the capture hook.');
        assert.equal(captured.model, model.id, `Captured request model must match ${model.id}.`);
        assert.equal(session.messages.at(-1)?.stopReason, 'aborted', 'Capture must abort the provider request.');
        const tools = [...(captured.tools ?? []), ...captured.input
          .filter(item => item.type === 'additional_tools' || item.type === 'tool_search_output')
          .flatMap(item => item.tools ?? [])];
        const names = new Set(tools.map(tool => tool.name));
        for (const name of ['read', 'bash', 'codemode']) assert.ok(names.has(name), `Missing tool after checkpoint replay (${model.id}): ${name}`);
        assert.equal(tools.find(tool => tool.name === 'codemode').type, 'custom', `Codemode grammar input must not become a JSON function (${model.id}).`);
        assert.equal(captured.input.filter(item => item.type === 'compaction').length, 1);
        assert.ok(!JSON.stringify(captured.input).includes('OpenAI Codex native compaction history ('), 'Local checkpoint placeholder must not leak.');
        console.log(`PASS: ${model.id}, ${format}, ${pass % 2 === 0 ? 'resume' : 'reload'} retains read, bash, grammar codemode, and exactly one checkpoint.`);
      } finally { session.dispose(); }
    }
  }
} finally { rmSync(cwd, { recursive: true, force: true }); }
