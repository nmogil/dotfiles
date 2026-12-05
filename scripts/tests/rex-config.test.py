#!/usr/bin/env python3
"""Installer behavior tests against the actual Mac Rex config validator."""
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[2]
REX = os.environ.get('REX_BIN') or shutil.which('rex') or str(
    Path.home()/'Library/Application Support/com.superlogical.rex/RexServer/Versions/Current/Rex Server.app/Contents/MacOS/rex'
)


@unittest.skipUnless(os.uname().sysname == 'Darwin' and Path(REX).is_file(), 'requires Mac Rex CLI')
class RexConfigTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.home = Path(self.tmp.name)/'home'
        self.home.mkdir()
        self.config = self.home/'.config/rex'
        self.env = dict(os.environ, HOME=str(self.home), XDG_CONFIG_HOME=str(self.home/'.config'), REX_BIN=REX)
        for name in ('REX_CONFIG', 'DOTFILES_REX_OVERLAY_DIR', 'DOTFILES_PI_SCAFFOLD_DIR', 'DOTFILES_LOCAL_ENV'):
            self.env.pop(name, None)

    def make_overlay(self, files):
        overlay = Path(self.tmp.name)/'private/rex'
        for relative, text in files.items():
            (overlay/relative).parent.mkdir(parents=True, exist_ok=True)
            (overlay/relative).write_text(text)
        self.env['DOTFILES_REX_OVERLAY_DIR'] = str(overlay)
        return overlay

    def snapshot(self, root=None):
        root = root or self.config
        if not root.exists():
            return None
        return {str(p.relative_to(root)): (p.read_bytes(), p.stat().st_mtime_ns)
                for p in sorted(root.rglob('*')) if p.is_file()}

    def run_setup(self, *args, script=None, expected=0):
        result = subprocess.run(['/bin/bash', str(script or ROOT/'scripts/setup-rex-config.sh'), *args],
                                env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, expected, result.stdout+result.stderr)
        return result

    def test_dry_run_and_check_never_create_configs(self):
        self.run_setup()
        self.assertFalse(self.config.exists())
        self.run_setup('--check', expected=1)
        self.assertFalse(self.config.exists())

    def test_apply_is_idempotent_and_check_detects_drift(self):
        self.run_setup('--apply')
        installed = {str(p.relative_to(self.config)): (p.read_bytes(), p.stat().st_mtime_ns)
                     for p in self.config.rglob('*') if p.is_file()}
        self.assertEqual(len(installed), 6)
        self.run_setup('--check')
        self.run_setup('--apply')
        self.run_setup('--dry-run')
        self.assertEqual(installed, {str(p.relative_to(self.config)): (p.read_bytes(), p.stat().st_mtime_ns)
                                    for p in self.config.rglob('*') if p.is_file()})
        with (self.config/'init.lua').open('a') as f:
            f.write('-- local change\n')
        self.run_setup('--check', expected=1)

    def test_conflicts_fail_before_copy_and_force_preserves_backup(self):
        self.config.mkdir(parents=True)
        original = 'rex.bind("cmd+d", "pane.split")\n'
        (self.config/'init.lua').write_text(original)
        (self.config/'keep.lua').write_text('-- unrelated file\n')
        preview = self.run_setup().stdout
        self.assertIn(f'would replace {self.config/"init.lua"} (differs; --apply needs --force', preview)
        self.assertIn(f'would install {self.config/"rex-image-paste/init.lua"}', preview)
        self.run_setup('--apply', expected=1)
        self.assertFalse((self.config/'rex-image-paste').exists())
        self.assertEqual((self.config/'init.lua').read_text(), original)
        self.run_setup('--apply', '--force')
        backups = list((self.home/'.local/state/dotfiles/rex-backups').glob('apply-*/init.lua'))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(), original)
        self.assertEqual((self.config/'keep.lua').read_text(), '-- unrelated file\n')
        self.run_setup('--check')

    def test_symlink_destinations_are_not_overwritten(self):
        self.config.mkdir(parents=True)
        outside = self.home/'outside.lua'
        outside.write_text('-- keep me\n')
        (self.config/'init.lua').symlink_to(outside)
        self.run_setup('--apply', '--force', expected=1)
        self.assertEqual(outside.read_text(), '-- keep me\n')
        (self.config/'init.lua').unlink()
        outside_dir = self.home/'outside-dir'
        outside_dir.mkdir()
        (self.config/'rex-image-paste').symlink_to(outside_dir)
        self.run_setup('--apply', expected=1)
        self.assertEqual(list(outside_dir.iterdir()), [])

    def test_vendor_checksum_failure_prevents_installation(self):
        fixture = Path(self.tmp.name)/'repo'
        (fixture/'scripts/lib').mkdir(parents=True)
        shutil.copytree(ROOT/'config/rex', fixture/'config/rex')
        shutil.copy2(ROOT/'scripts/setup-rex-config.sh', fixture/'scripts/setup-rex-config.sh')
        shutil.copy2(ROOT/'scripts/lib/local-env.sh', fixture/'scripts/lib/local-env.sh')
        (fixture/'config/rex/rex-image-paste/init.lua').write_text('error("must not execute")\n')
        result = self.run_setup('--apply', script=fixture/'scripts/setup-rex-config.sh', expected=1)
        self.assertIn('init.lua: FAILED', result.stdout + result.stderr)
        self.assertIn('did NOT match', result.stdout + result.stderr)
        self.assertNotIn('must not execute', result.stdout + result.stderr)
        self.assertFalse(self.config.exists())

    # --- private overlay -------------------------------------------------

    OVERLAY_ACTION = 'rex.action({ name = "overlay_probe", title = "Probe", run = function() end })\n'

    def test_overlay_is_installed_beside_init_and_loaded(self):
        self.make_overlay({
            'dotfiles_private.lua': 'require("probe_pkg")\n',
            'probe_pkg/init.lua': self.OVERLAY_ACTION,
            'README.md': 'docs only\n',
            'targets.example.json': '{}\n',
        })
        result = self.run_setup('--apply')
        self.assertIn('Private overlay:', result.stdout)
        self.assertTrue((self.config/'dotfiles_private.lua').is_file())
        self.assertTrue((self.config/'probe_pkg/init.lua').is_file())
        self.assertFalse((self.config/'README.md').exists())
        self.assertFalse((self.config/'targets.example.json').exists())
        check = self.run_setup('--check')
        self.assertIn('actions: 2', check.stdout + check.stderr)  # image_paste + overlay_probe

    def test_overlay_can_also_come_from_the_scaffold_sibling(self):
        overlay = self.make_overlay({'dotfiles_private.lua': self.OVERLAY_ACTION})
        del self.env['DOTFILES_REX_OVERLAY_DIR']
        self.env['DOTFILES_PI_SCAFFOLD_DIR'] = str(overlay.parent/'pi-scaffold')
        self.run_setup('--apply')
        self.assertTrue((self.config/'dotfiles_private.lua').is_file())

    def test_pi_resume_trust_rules_are_in_force(self):
        # Rex runs a reported resume command only if a rule trusts it; Pi needs ours.
        import json
        T = Path(self.tmp.name) / 'check'
        shutil.copytree(ROOT / 'config/rex', T)
        r = subprocess.run([REX, 'config', 'check', '--json', str(T / 'init.lua')], capture_output=True, text=True,
                           env=dict(self.env, REX_CONFIG=str(T / 'init.lua')))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        report = json.loads(r.stdout)
        self.assertEqual(report.get('diagnostics') or [], [], report.get('diagnostics'))
        if 'resume_rules' not in report:
            self.skipTest('this Rex has no resume rules')
        ours = {x['name']: x for x in report['resume_rules'] if not x.get('built_in')}
        uuid, under = {'match': 'uuid'}, {'dir': '~/.pi', 'match': 'under'}
        expected = {
            'pi': ['pi', '--session', uuid],
            'pi_profile': ['pi', '--agent-dir', under, '--session', uuid],
            'pi_profile_sessions': ['pi', '--agent-dir', under, '--session-dir', under, '--session', uuid],
        }
        self.assertEqual(set(ours), set(expected), 'no other custom resume rules')
        for name, command in expected.items():
            self.assertIn(name, ours)
            self.assertEqual(ours[name]['rule']['command'], command)
            self.assertFalse(ours[name]['rule'].get('flags'), f'{name} must not have a flags table')

    def test_pi_resume_rules_load_on_every_installed_rex(self):
        # Every Rex the Mac has staged (Versions/*): the config loads without
        # diagnostics, and our three Pi rules are in force whether or not that Rex
        # ships a built-in `pi` rule. Temp HOME and no autostart: the running
        # server is never contacted.
        import glob, json
        found = sorted(glob.glob(str(Path.home()/'Library/Application Support/com.superlogical.rex/RexServer'
                                     '/Versions/*/Rex Server.app/Contents/MacOS/rex')))
        if not found:
            self.skipTest('no staged Rex versions')
        T = Path(self.tmp.name)/'versions'
        shutil.copytree(ROOT/'config/rex', T)
        empty = T/'empty.lua'
        empty.write_text('-- no rules\n')
        uuid, under = {'match': 'uuid'}, {'dir': '~/.pi', 'match': 'under'}
        expected = {
            'pi': ['pi', '--session', uuid],
            'pi_profile': ['pi', '--agent-dir', under, '--session', uuid],
            'pi_profile_sessions': ['pi', '--agent-dir', under, '--session-dir', under, '--session', uuid],
        }
        env = dict(self.env, HOME=str(self.home))
        env.pop('REX_CONFIG', None)
        for rex in found:
            with self.subTest(rex=rex):
                def check(path):
                    r = subprocess.run([rex, '--autostart=false', 'config', 'check', '--json', str(path)],
                                       capture_output=True, text=True, env=env)
                    self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                    return json.loads(r.stdout)
                report = check(T/'init.lua')
                self.assertEqual(report.get('diagnostics') or [], [])
                ours = {x['name']: x['rule']['command'] for x in report['resume_rules'] if not x.get('built_in')}
                self.assertEqual(ours, expected)
                built_in = {x['name'] for x in check(empty)['resume_rules'] if x.get('built_in')}
                print(f"\n  {rex.split('/Versions/')[1].split('/')[0]}: built-in pi rule: {'pi' in built_in}", end='')

    def test_init_without_overlay_still_validates(self):
        self.run_setup('--apply')
        self.assertFalse((self.config/'dotfiles_private.lua').exists())
        self.run_setup('--check')

    def test_broken_overlay_fails_the_check(self):
        self.make_overlay({'dotfiles_private.lua': 'require("missing_dependency")\n'})
        self.run_setup('--apply', expected=1)  # staged config check fails loudly
        self.assertFalse(self.config.exists())  # nothing was installed
        self.config.mkdir(parents=True)
        (self.config/'keep.lua').write_text('-- unrelated file\n')
        before = self.snapshot()
        result = self.run_setup('--apply', expected=1)
        self.assertIn('nothing installed', result.stderr)
        self.assertEqual(self.snapshot(), before)  # DEST not modified

    def test_staged_check_sees_existing_destination_files(self):
        # The overlay may rely on files that stay in DEST (machine-local modules).
        self.make_overlay({'dotfiles_private.lua': 'require("machine_local")\n'})
        self.config.mkdir(parents=True)
        (self.config/'machine_local.lua').write_text(self.OVERLAY_ACTION)
        self.run_setup('--apply')
        self.assertIn('actions: 2', self.run_setup('--check').stdout)

    def test_overlay_error_mentioning_module_not_found_still_fails(self):
        for text in ('error("module dotfiles_private not found")\n',
                     "error(\"module 'dotfiles_private' not found\")\n"):
            with self.subTest(text=text):
                shutil.rmtree(Path(self.tmp.name)/'private', ignore_errors=True)
                self.make_overlay({'dotfiles_private.lua': text})
                self.run_setup('--apply', expected=1)
                self.assertFalse(self.config.exists())

    def test_overlay_package_directory_form_is_loaded(self):
        self.make_overlay({'dotfiles_private/init.lua': self.OVERLAY_ACTION})
        self.run_setup('--apply')
        self.assertIn('actions: 2', self.run_setup('--check').stdout)

    def test_overlay_loads_beside_a_custom_rex_config(self):
        custom = self.home/'custom/rex/main.lua'
        self.env['REX_CONFIG'] = str(custom)
        self.make_overlay({'dotfiles_private.lua': self.OVERLAY_ACTION})
        self.run_setup('--apply')
        self.assertTrue((custom.parent/'dotfiles_private.lua').is_file())
        self.assertTrue((custom.parent/'rex-image-paste/init.lua').is_file())
        self.assertIn('actions: 2', self.run_setup('--check').stdout)
        self.assertFalse(self.config.exists())

    def test_overlay_dir_trailing_slash_is_normalized(self):
        overlay = self.make_overlay({'dotfiles_private.lua': self.OVERLAY_ACTION})
        self.env['DOTFILES_REX_OVERLAY_DIR'] = str(overlay) + '//'
        self.run_setup('--apply')
        self.assertTrue((self.config/'dotfiles_private.lua').is_file())

    def test_overlay_must_not_ship_the_machine_local_allowlist(self):
        self.config.mkdir(parents=True)
        allowlist = self.config/'transfer-targets.json'
        allowlist.write_text('{"local": {}}\n')
        for name in ('transfer-targets.json', 'Transfer-Targets.JSON'):
            with self.subTest(name=name):
                shutil.rmtree(Path(self.tmp.name)/'private', ignore_errors=True)
                self.make_overlay({'dotfiles_private.lua': self.OVERLAY_ACTION, name: '{}\n'})
                result = self.run_setup('--apply', '--force', expected=1)
                self.assertIn('machine-local', result.stderr)
                self.assertEqual(allowlist.read_text(), '{"local": {}}\n')
                self.assertEqual(sorted(p.name for p in self.config.iterdir()), ['transfer-targets.json'])
        # A valid overlay leaves the existing machine-local allowlist alone.
        shutil.rmtree(Path(self.tmp.name)/'private')
        self.make_overlay({'dotfiles_private.lua': self.OVERLAY_ACTION})
        self.run_setup('--apply')
        self.assertEqual(allowlist.read_text(), '{"local": {}}\n')

    def test_destination_map_collisions_are_refused(self):
        cases = (
            # Custom config basename equal to an overlay file: same destination twice.
            ('dotfiles_private.lua', {'dotfiles_private.lua': self.OVERLAY_ACTION}),
            # Case-folded collisions (the Mac filesystem is case-insensitive).
            (None, {'INIT.LUA': '-- hijack\n'}),
            ('Main.lua', {'main.LUA': '-- hijack\n'}),
            (None, {'Rex-Image-Paste/x.lua': '-- hijack\n'}),
            (None, {'REX-IMAGE-PASTE': '-- file where a directory goes\n'}),
            # File/directory conflict inside the destination map.
            ('probe.lua', {'probe.lua/x.lua': '--\n'}),
        )
        for config_name, files in cases:
            with self.subTest(config=config_name, files=list(files)):
                shutil.rmtree(Path(self.tmp.name)/'private', ignore_errors=True)
                if config_name:
                    self.env['REX_CONFIG'] = str(self.config/config_name)
                else:
                    self.env.pop('REX_CONFIG', None)
                self.make_overlay(files)
                for mode in ((), ('--apply', '--force')):
                    self.run_setup(*mode, expected=1)
                    self.assertFalse(self.config.exists())

    def test_existing_file_where_overlay_needs_a_directory_is_refused(self):
        self.make_overlay({'probe_pkg/init.lua': self.OVERLAY_ACTION})
        self.config.mkdir(parents=True)
        (self.config/'probe_pkg').write_text('-- a file, not a directory\n')
        before = self.snapshot()
        result = self.run_setup('--apply', '--force', expected=1)
        self.assertIn('Not a directory', result.stderr)
        self.assertEqual(self.snapshot(), before)

    def test_replacement_is_atomic_and_does_not_write_through_hardlinks(self):
        self.config.mkdir(parents=True)
        outside = self.home/'outside.lua'
        outside.write_text('-- shared content\n')
        os.link(outside, self.config/'init.lua')
        self.run_setup('--apply', '--force')
        self.assertEqual(outside.read_text(), '-- shared content\n')
        self.assertEqual((self.config/'init.lua').read_bytes(), (ROOT/'config/rex/init.lua').read_bytes())
        backups = list((self.home/'.local/state/dotfiles/rex-backups').glob('apply-*/init.lua'))
        self.assertEqual([b.read_text() for b in backups], ['-- shared content\n'])
        self.assertEqual([p.name for p in self.config.rglob('.rex-config.*')], [])
        self.run_setup('--check')

    def test_overlay_cannot_replace_public_config_or_use_unsafe_paths(self):
        for files in ({'init.lua': '-- hijack\n'},
                      {'rex-image-paste/init.lua': '-- hijack\n'},
                      {'bad name.lua': '--\n'}):
            with self.subTest(files=list(files)):
                shutil.rmtree(Path(self.tmp.name)/'private', ignore_errors=True)
                self.make_overlay(files)
                self.run_setup('--apply', expected=1)
                self.assertFalse(self.config.exists())

    def test_overlay_symlinks_are_refused(self):
        overlay = self.make_overlay({'dotfiles_private.lua': self.OVERLAY_ACTION})
        (overlay/'linked.lua').symlink_to(overlay/'dotfiles_private.lua')
        self.run_setup('--apply', expected=1)
        self.assertFalse(self.config.exists())

    def test_overlay_file_conflicts_follow_force_and_backup_rules(self):
        self.make_overlay({'dotfiles_private.lua': self.OVERLAY_ACTION})
        self.config.mkdir(parents=True)
        (self.config/'dotfiles_private.lua').write_text('-- mine\n')
        self.run_setup('--apply', expected=1)
        self.assertEqual((self.config/'dotfiles_private.lua').read_text(), '-- mine\n')
        self.run_setup('--apply', '--force')
        backups = list((self.home/'.local/state/dotfiles/rex-backups').glob('apply-*/dotfiles_private.lua'))
        self.assertEqual([b.read_text() for b in backups], ['-- mine\n'])


    # --- Leaf's managed block ----------------------------------------------

    def leaf_block(self, open_line='idle'):
        """The block `leaf rex install` appends, with a plugin Rex can load."""
        plugin = self.config/'plugins/leaf/init.lua'
        plugin.parent.mkdir(parents=True, exist_ok=True)
        plugin.write_text('return { setup = function() end }\n')
        return ('-- >>> leaf >>>\n'
                '-- Managed by `leaf rex install`; `leaf rex uninstall` removes it.\n'
                '-- plugin: 0123456789abcdef\n'
                f'dofile("{plugin}").setup({{ bin = {{ "{self.home}/.local/bin/leaf" }} }})\n'
                f'-- open: {open_line}\n'
                '-- <<< leaf <<<\n')

    @staticmethod
    def leaf_appended(content, block):
        """init.lua after `leaf rex install`: trailing newlines trimmed, a blank line, the block."""
        return content.rstrip('\n') + '\n\n' + block

    def repo_init(self):
        return (ROOT/'config/rex/init.lua').read_text()

    def backups(self):
        return sorted((self.home/'.local/state/dotfiles/rex-backups').glob('apply-*/init.lua'))

    def test_leaf_block_survives_apply_and_check_is_clean(self):
        self.run_setup('--apply')
        live = self.leaf_appended(self.repo_init(), self.leaf_block())
        (self.config/'init.lua').write_text(live)
        preview = self.run_setup().stdout
        self.assertNotIn('would replace', preview)
        self.assertIn('Leaf block', preview)
        self.run_setup('--check')
        self.run_setup('--apply')
        self.assertEqual((self.config/'init.lua').read_text(), live)
        self.assertEqual(self.backups(), [])

    def test_leaf_block_with_a_changed_open_line_is_still_clean(self):
        self.run_setup('--apply')
        live = self.leaf_appended(self.repo_init(), self.leaf_block('document diff'))
        (self.config/'init.lua').write_text(live)
        self.run_setup('--check')
        self.run_setup('--apply')
        self.assertEqual((self.config/'init.lua').read_text(), live)

    def test_fresh_apply_keeps_a_leaf_block_that_is_already_there(self):
        # Leaf installed before the dotfiles: init.lua holds only Leaf's block.
        self.config.mkdir(parents=True)
        block = self.leaf_block()
        (self.config/'init.lua').write_text(block)
        self.run_setup('--apply', expected=1)
        self.assertEqual((self.config/'init.lua').read_text(), block)
        self.run_setup('--apply', '--force')
        self.assertEqual((self.config/'init.lua').read_text(), self.leaf_appended(self.repo_init(), block))
        self.assertEqual([b.read_text() for b in self.backups()], [block])
        self.run_setup('--check')

    def test_force_keeps_the_leaf_block_and_backs_up_the_rest(self):
        self.config.mkdir(parents=True)
        block = self.leaf_block('document')
        original = self.leaf_appended('rex.bind("cmd+d", "pane.split")\n', block)
        (self.config/'init.lua').write_text(original)
        self.assertIn('would replace', self.run_setup().stdout)
        self.run_setup('--check', expected=1)
        self.run_setup('--apply', expected=1)
        self.assertEqual((self.config/'init.lua').read_text(), original)
        self.run_setup('--apply', '--force')
        self.assertEqual((self.config/'init.lua').read_text(), self.leaf_appended(self.repo_init(), block))
        self.assertEqual([b.read_text() for b in self.backups()], [original])
        self.assertEqual((self.config/'init.lua').stat().st_mode, (ROOT/'config/rex/init.lua').stat().st_mode)
        self.run_setup('--check')

    def test_malformed_leaf_block_counts_as_drift(self):
        good = self.leaf_block()
        lines = good.splitlines(keepends=True)
        cases = {
            'unterminated': ''.join(lines[:-1]),
            'no end marker newline': good[:-1],
            'begin marker only': '-- >>> leaf >>>\n',
            'end marker only': '-- <<< leaf <<<\n',
            'extra line inside': ''.join(lines[:4] + ['leaf_probe = 1\n'] + lines[4:]),
            'carriage return hides code': good.replace('-- open: idle\n', '-- open: idle\rleaf_probe = 1\n'),
            'missing open line': ''.join(lines[:4] + lines[5:]),
            'bad plugin hash': good.replace('0123456789abcdef', 'not-a-hash'),
            'text after the block': good + 'rex.bind("cmd+d", "pane.split")\n',
            'two blocks': good + '\n' + good,
            'indented marker': good.replace('-- <<< leaf <<<', '  -- <<< leaf <<<'),
        }
        for name, block in cases.items():
            with self.subTest(name):
                shutil.rmtree(self.config, ignore_errors=True)
                shutil.rmtree(self.home/'.local', ignore_errors=True)
                self.run_setup('--apply')
                self.leaf_block()  # the plugin file, so only the block shape decides
                live = self.leaf_appended(self.repo_init(), block).encode()
                (self.config/'init.lua').write_bytes(live)
                self.assertIn('would replace', self.run_setup().stdout)
                self.run_setup('--check', expected=1)
                self.run_setup('--apply', expected=1)
                self.assertEqual((self.config/'init.lua').read_bytes(), live)
                self.run_setup('--apply', '--force')
                self.assertEqual((self.config/'init.lua').read_bytes(), (ROOT/'config/rex/init.lua').read_bytes())
                self.assertEqual([b.read_bytes() for b in self.backups()], [live])

    EVIL = 'error("LEAF_EVIL_EVALUATED")\n'

    def assert_drift_never_evaluated(self, live):
        """live (bytes) in init.lua: drift everywhere, and Rex never runs code it names."""
        (self.config/'init.lua').write_bytes(live)
        outputs = [self.run_setup().stdout]
        self.assertIn('would replace', outputs[0])
        outputs.append(self.run_setup('--check', expected=1).stdout)
        outputs.append(self.run_setup('--apply', expected=1).stderr)
        self.assertEqual((self.config/'init.lua').read_bytes(), live)
        result = self.run_setup('--apply', '--force')
        outputs.append(result.stdout + result.stderr)
        self.assertEqual((self.config/'init.lua').read_bytes(), (ROOT/'config/rex/init.lua').read_bytes())
        for output in outputs:
            self.assertNotIn('LEAF_EVIL_EVALUATED', output)

    def test_substituted_leaf_loader_is_drift_and_never_evaluated(self):
        good = self.leaf_block()
        plugin = str(self.config/'plugins/leaf/init.lua')
        bin_path = f'{self.home}/.local/bin/leaf'
        evil = self.home/'evil.lua'
        other = self.home/'other/rex/plugins/leaf/init.lua'
        other.parent.mkdir(parents=True)
        escaped = plugin.replace('/', '\\47')  # the same file, in an escape Leaf never writes
        cases = {
            'another file': good.replace(f'"{plugin}"', f'"{evil}"'),
            'another config dir': good.replace(f'"{plugin}"', f'"{other}"'),
            'escaped path': good.replace(f'"{plugin}"', f'"{escaped}"'),
            'quote escape': good.replace(f'"{plugin}"', f'"{plugin}\\"..\\""'),
            'relative path': good.replace(f'"{plugin}"', '"plugins/leaf/init.lua"'),
            'another bin': good.replace(f'"{bin_path}"', '"/tmp/leaf"'),
            'two bins': good.replace(f'"{bin_path}"', f'"{bin_path}", "--evil"'),
        }
        for name, block in cases.items():
            with self.subTest(name):
                shutil.rmtree(self.config, ignore_errors=True)
                shutil.rmtree(self.home/'.local', ignore_errors=True)
                self.run_setup('--apply')
                self.leaf_block()
                evil.write_text(self.EVIL)
                other.write_text(self.EVIL)
                self.assertNotEqual(block, good)
                self.assert_drift_never_evaluated(self.leaf_appended(self.repo_init(), block).encode())

    def test_validation_never_loads_the_leaf_plugin(self):
        # A valid block whose plugin fails if anything loads it: every mode must
        # still pass, because validation never sees Leaf's block or plugin.
        self.run_setup('--apply')
        block = self.leaf_block()
        (self.config/'plugins/leaf/init.lua').write_text(self.EVIL)
        live = self.leaf_appended(self.repo_init(), block)
        (self.config/'init.lua').write_text(live)
        outputs = []
        for args in ((), ('--check',), ('--apply',)):
            result = self.run_setup(*args)
            outputs.append(result.stdout + result.stderr)
        self.assertEqual((self.config/'init.lua').read_text(), live)
        mine = self.leaf_appended('rex.bind("cmd+d", "pane.split")\n', block)
        (self.config/'init.lua').write_text(mine)
        result = self.run_setup('--apply', '--force')
        outputs.append(result.stdout + result.stderr)
        self.assertEqual((self.config/'init.lua').read_text(), live)
        result = self.run_setup('--check')
        outputs.append(result.stdout + result.stderr)
        for output in outputs:
            self.assertNotIn('LEAF_EVIL_EVALUATED', output)

    def test_leaf_block_in_invalid_utf8_counts_as_drift(self):
        self.run_setup('--apply')
        live = b'-- \xff\n' + self.leaf_appended(self.repo_init(), self.leaf_block()).encode()
        self.assert_drift_never_evaluated(live)

    def test_custom_config_name_cannot_overwrite_the_transfer_allowlist(self):
        self.config.mkdir(parents=True)
        allowlist = self.config/'transfer-targets.json'
        allowlist.write_text('{"Steve": {"ssh": "remote"}}\n')
        for name in ('transfer-targets.json', 'Transfer-Targets.JSON'):
            with self.subTest(name=name):
                self.env['REX_CONFIG'] = str(self.config/name)
                self.run_setup(expected=1)
                self.run_setup('--apply', '--force', expected=1)
                self.assertEqual(allowlist.read_text(), '{"Steve": {"ssh": "remote"}}\n')
        self.env.pop('REX_CONFIG')


@unittest.skipUnless(os.uname().sysname == 'Darwin', 'the installer applies on macOS only')
class RexConfigStubRexTest(unittest.TestCase):
    """setup-rex-config.sh against a stub Rex CLI that logs what each check loads."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        root = Path(self.tmp.name)
        self.home = root/'home'
        self.home.mkdir()
        self.config = self.home/'.config/rex'
        self.log = root/'rex.log'
        self.append = root/'append.lua'
        stub = root/'rex'
        stub.write_text(
            '#!/bin/sh\n'
            'for a; do file="$a"; done\n'
            'echo "check $file" >> "$STUB_LOG"\n'
            'grep -o \'dofile("[^"]*")\' "$file" | sed \'s/^dofile("//; s/")$//\' | while read -r p; do\n'
            '  if [ -f "$p" ] && [ ! -L "$p" ]; then echo "loads $p" >> "$STUB_LOG"; else echo "missing $p" >> "$STUB_LOG"; fi\n'
            'done\n'
            '[ ! -e "$(dirname "$file")/plugins/leaf" ] || echo "staged plugins/leaf beside $file" >> "$STUB_LOG"\n'
            'if [ -n "${STUB_APPEND:-}" ] && [ "$file" != "$STUB_LIVE" ] && [ ! -e "$STUB_APPEND.done" ]; then\n'
            '  mkdir -p "$(dirname "$STUB_LIVE")" && cat "$STUB_APPEND" >> "$STUB_LIVE" && touch "$STUB_APPEND.done"\n'
            'fi\n')
        stub.chmod(0o755)
        self.env = dict(os.environ, HOME=str(self.home), XDG_CONFIG_HOME=str(self.home/'.config'),
                        REX_BIN=str(stub), STUB_LOG=str(self.log), STUB_LIVE=str(self.config/'init.lua'))
        for name in ('REX_CONFIG', 'DOTFILES_REX_OVERLAY_DIR', 'DOTFILES_PI_SCAFFOLD_DIR', 'DOTFILES_LOCAL_ENV'):
            self.env.pop(name, None)

    def run_setup(self, *args, expected=0):
        result = subprocess.run(['/bin/bash', str(ROOT/'scripts/setup-rex-config.sh'), *args],
                                env=self.env, capture_output=True, text=True)
        self.assertEqual(result.returncode, expected, result.stdout + result.stderr)
        return result

    def leaf_block(self):
        plugin = self.config/'plugins/leaf/init.lua'
        plugin.parent.mkdir(parents=True, exist_ok=True)
        plugin.write_text('return { setup = function() end }\n')
        return ('-- >>> leaf >>>\n'
                '-- Managed by `leaf rex install`; `leaf rex uninstall` removes it.\n'
                '-- plugin: 0123456789abcdef\n'
                f'dofile("{plugin}").setup({{ bin = {{ "{self.home}/.local/bin/leaf" }} }})\n'
                '-- open: idle\n'
                '-- <<< leaf <<<\n')

    def test_validation_never_names_or_stages_the_leaf_plugin(self):
        self.config.mkdir(parents=True)
        block = self.leaf_block()
        (self.config/'init.lua').write_text('-- mine\n\n' + block)
        self.run_setup('--apply', '--force')
        repo = (ROOT/'config/rex/init.lua').read_text().rstrip('\n')
        self.assertEqual((self.config/'init.lua').read_text(), repo + '\n\n' + block)
        self.run_setup('--check')
        lines = self.log.read_text().splitlines()
        checked = [l.split(' ', 1)[1] for l in lines if l.startswith('check ')]
        self.assertGreaterEqual(len(checked), 2, lines)
        self.assertNotIn(str(self.config/'init.lua'), [os.path.normpath(c) for c in checked])
        self.assertEqual([l for l in lines if not l.startswith('check ')], [],
                         'no checked file loads a plugin or has plugins/leaf beside it')

    def test_init_lua_created_during_apply_is_not_overwritten(self):
        self.append.write_text(self.leaf_block())
        self.env['STUB_APPEND'] = str(self.append)
        result = self.run_setup('--apply', expected=1)
        self.assertIn('changed while applying', result.stderr)
        self.assertEqual((self.config/'init.lua').read_text(), self.append.read_text())
        self.assertFalse((self.home/'.local/state/dotfiles/rex-backups').exists())

    def test_leaf_block_added_during_forced_apply_is_not_dropped(self):
        self.config.mkdir(parents=True)
        (self.config/'init.lua').write_text('-- mine\n')
        self.append.write_text('\n' + self.leaf_block())
        self.env['STUB_APPEND'] = str(self.append)
        result = self.run_setup('--apply', '--force', expected=1)
        self.assertIn('changed while applying', result.stderr)
        self.assertEqual((self.config/'init.lua').read_text(), '-- mine\n' + self.append.read_text())
        self.assertFalse((self.home/'.local/state/dotfiles/rex-backups').exists())


if __name__ == '__main__':
    unittest.main()
