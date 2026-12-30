import shutil
import sys
import os
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from action_harness import STUBS, run_action

LOG = """
import * as fs from 'fs';
const log = (event) => fs.appendFileSync(process.env.TEST_CALLS, JSON.stringify(event) + '\\n');
const wait = (ms) => new Promise((r) => setTimeout(r, ms));
"""
EXEC = LOG + """
export const exec = async (cmd, args) => {
  if (cmd === 'python3') {
    log('start vm');
    throw new Error('stop here');
  }
  if (args.includes('install')) {
    log('install begins');
    await wait(%d);
    if (%s) throw new Error('install broke');
    log('install ends');
  }
  return 0;
};
"""
CACHE = LOG + """
export const restoreCache = async (paths, key) => {
  if (key.startsWith('apt-pkgs-')) return undefined;
  log('restore begins');
  await wait(%d);
  log('restore ends');
  return key;
};
export const saveCache = async () => {};
"""
# Records the log groups and the outputs, and fails to create "bad-dir".
CORE = (STUBS["core"]
        .replace("startGroup = () => {}", "startGroup = (name) => log(name)")
        .replace("endGroup = () => {}", "endGroup = () => log('group ends')")
        .replace("setOutput = () => {}", "setOutput = (name, value) => log(name + '=' + value)")
        .replace("import * as fs from 'fs';", LOG)) + """
import { syncBuiltinESMExports } from 'module';
import realFs from 'fs';
const mkdirSync = realFs.mkdirSync;
realFs.mkdirSync = (dir, options) => {
  if (dir === 'bad-dir') throw new Error('mkdir broke');
  return mkdirSync(dir, options);
};
syncBuiltinESMExports();
"""
# Records and refuses each change of a kernel setting.
SYSCTL = (EXEC % (200, "false")).replace("async (cmd, args) => {", """async (cmd, args) => {
  if (args[0] === 'sysctl') {
    log([cmd, ...args]);
    await wait(100);
    log('sysctl ends');
    if (%s) throw new Error('sysctl broke');
    return 0;
  }""")


def run(install_ms, restore_ms, install_fails=False, inputs=None, stubs=None,
        **kwargs):
    # The harness sets a cache-dir, which turns the parallel restore off.
    return run_action({"cache-dir": "", **(inputs or {})}, stubs={
        "exec": EXEC % (install_ms, "true" if install_fails else "false"),
        "cache": CACHE % restore_ms, **(stubs or {}),
    }, **kwargs)


@unittest.skipUnless(shutil.which("node"), "needs node")
class ParallelSetupTest(unittest.TestCase):
    def test_vm_waits_for_a_slow_install(self):
        events = run(install_ms=600, restore_ms=200)
        self.assertCountEqual(events[:2], ["install begins", "restore begins"])
        self.assertEqual(events[2:], ["restore ends", "install ends", "start vm"])

    def test_vm_waits_for_a_slow_restore(self):
        events = run(install_ms=200, restore_ms=600)
        self.assertCountEqual(events[:2], ["install begins", "restore begins"])
        self.assertEqual(events[2:], ["install ends", "restore ends", "start vm"])

    def test_install_failure_during_the_restore_is_reported(self):
        events = run(install_ms=0, restore_ms=300, install_fails=True,
                     error="install broke")
        self.assertIn("restore ends", events)
        self.assertNotIn("start vm", events)

    def test_install_failure_after_the_restore_is_reported(self):
        events = run(install_ms=300, restore_ms=0, install_fails=True,
                     error="install broke")
        self.assertIn("restore ends", events)
        self.assertNotIn("start vm", events)

    def test_vm_waits_for_the_install_without_a_cache(self):
        self.assertEqual(run(install_ms=200, restore_ms=0,
                             inputs={"disable-cache": "true"}),
                         ["install begins", "install ends", "start vm"])

    def test_no_install_when_a_directory_cannot_be_created(self):
        for name in ("data-dir", "cache-dir"):
            with self.subTest(name):
                self.assertEqual(
                    run_action({name: "bad-dir"}, error="mkdir broke",
                               stubs={"core": CORE, "exec": EXEC % (0, "false")}),
                    ["Configuration AnyVM.org", "group ends"])

    def test_log_group_ends_after_both(self):
        events = run(install_ms=300, restore_ms=0, stubs={"core": CORE})
        begin = events.index("Installing dependencies and restoring cache")
        self.assertCountEqual(events[begin + 1:begin + 4],
                              ["install begins", "restore begins", "restore ends"])
        self.assertEqual(events[begin + 4:begin + 7],
                         ["install ends", "group ends", "cache-after-prepare-hit=false"])

    def test_other_hosts_stop_at_a_failed_install(self):
        for platform in ("darwin", "win32"):
            with self.subTest(platform):
                self.assertEqual(run(install_ms=0, restore_ms=0, install_fails=True,
                                     platform=platform, error="install broke"),
                                 ["install begins"])

    def test_other_hosts_restore_after_the_install(self):
        for platform in ("darwin", "win32"):
            with self.subTest(platform):
                self.assertEqual(run(install_ms=200, restore_ms=0, platform=platform),
                                 ["install begins", "install ends",
                                  "restore begins", "restore ends", "start vm"])

    def test_failed_install_keeps_the_files_in_a_cache_dir(self):
        miss = (CACHE % 0).replace("return key;", "return undefined;")
        for inputs in ({}, {"prepare": "x", "cache-after-prepare": "true"}):
            with self.subTest(inputs), tempfile.TemporaryDirectory() as shared:
                open(os.path.join(shared, "keep"), "w").close()
                events = run(install_ms=200, restore_ms=0, install_fails=True,
                             inputs={"cache-dir": shared, **inputs},
                             stubs={"cache": miss}, error="install broke")
                self.assertEqual(events, ["install begins"])
                self.assertEqual(os.listdir(shared), ["keep"])

    def test_vm_waits_for_the_install_with_a_prepared_image(self):
        # A hit of the prepared image skips the base image, a miss does not.
        for result, restores, hit in (("key", 1, "true"), ("undefined", 2, "false")):
            with self.subTest(hit):
                cache = (CACHE % 0).replace(
                    "return key;",
                    "return key.includes('-prep-') ? %s : key;" % result)
                events = run(install_ms=300, restore_ms=0,
                             inputs={"prepare": "x", "cache-after-prepare": "true"},
                             stubs={"core": CORE, "cache": cache})
                self.assertEqual(events.count("restore ends"), restores)
                begin = events.index("install ends")
                self.assertNotIn("restore begins", events[begin:])
                self.assertEqual(events[begin:begin + 3],
                                 ["install ends", "group ends",
                                  "cache-after-prepare-hit=" + hit])

    def test_disk_writes_are_put_off_before_both(self):
        for fails in ("false", "true"):
            with self.subTest(fails=fails):
                events = run(install_ms=0, restore_ms=400, runner="github-hosted",
                             stubs={"exec": SYSCTL % fails})
                self.assertEqual(events[:2], [["sudo", "sysctl", "-w", "vm.dirty_background_ratio=60",
                                               "vm.dirty_ratio=80", "vm.dirty_expire_centisecs=12000"],
                                              "sysctl ends"])
                self.assertCountEqual(events[2:4], ["install begins", "restore begins"])
                self.assertEqual(events[4:], ["install ends", "restore ends", "start vm"])

    def test_kernel_settings_stay_in_every_other_case(self):
        with tempfile.TemporaryDirectory() as shared:
            for kwargs in ({"runner": "self-hosted"},
                           {"runner": "github-hosted", "platform": "darwin"},
                           {"runner": "github-hosted", "inputs": {"cache-dir": shared}},
                           {"runner": "github-hosted", "inputs": {"disable-cache": "true"}}):
                with self.subTest(kwargs):
                    events = run(install_ms=0, restore_ms=0, stubs={"exec": SYSCTL % "false"}, **kwargs)
                    self.assertEqual([e for e in events if "sysctl" in e], [])
                    self.assertEqual(events[-1], "start vm")


if __name__ == "__main__":
    unittest.main()
