import json
import os
import shutil
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# index.js runs up to the anyvm.py call that starts the VM. These stubs stand
# in for the packages and the download; the call itself is recorded and fails,
# which ends the run.
STUBS = {
    "core": """
import * as fs from 'fs';
export const getInput = (name) => (process.env['INPUT_' + name.toUpperCase()] || '').trim();
export const info = () => {};
export const warning = () => {};
export const startGroup = () => {};
export const endGroup = () => {};
export const setOutput = () => {};
export const setFailed = (message) => fs.writeSync(2, message);
""",
    "exec": """
import * as fs from 'fs';
export const exec = async (cmd, args) => {
  if (cmd !== 'python3') return 0;
  fs.writeFileSync(process.env.TEST_ARGS, JSON.stringify(args));
  throw new Error('stop here');
};
""",
    "cache": """
export const restoreCache = async () => {};
export const saveCache = async () => {};
""",
}
PRELOAD = """
import https from 'node:https';
import { syncBuiltinESMExports } from 'node:module';
import { Readable } from 'node:stream';
https.get = (url, callback) => {
  const response = Readable.from(['# anyvm.py']);
  response.statusCode = 200;
  callback(response);
  return { on() {} };
};
syncBuiltinESMExports();
Object.defineProperty(process, 'platform', { value: 'linux' });
"""


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="ascii", newline="\n") as f:
        f.write(text)


@unittest.skipUnless(shutil.which("node"), "needs node")
class DnsServerInputTest(unittest.TestCase):
    def run_action(self, dns_server=""):
        """Return the arguments of the anyvm.py call."""
        with tempfile.TemporaryDirectory() as tmp:
            action = os.path.join(tmp, "action")
            os.mkdir(action)
            shutil.copy(os.path.join(ROOT, "index.js"), action)
            write(os.path.join(action, "package.json"), '{"type": "module"}')
            write(os.path.join(action, "preload.js"), PRELOAD)
            write(os.path.join(action, "conf", "default.release.conf"),
                  "DEFAULT_RELEASE=1.0\n")
            write(os.path.join(action, "conf", "1.0.conf"),
                  "BUILDER_VERSION=2.0.0\nANYVM_VERSION=0.8.0\n")
            for name, text in STUBS.items():
                package = os.path.join(action, "node_modules", "@actions", name)
                write(os.path.join(package, "package.json"),
                      '{"type": "module", "main": "index.js"}')
                write(os.path.join(package, "index.js"), text)
            env = dict(os.environ, HOME=tmp, TMPDIR=tmp, TEMP=tmp, TMP=tmp,
                       TEST_ARGS=os.path.join(tmp, "args"),
                       INPUT_OSNAME="testos")
            env["INPUT_DNS-SERVER"] = dns_server
            p = subprocess.run(
                ["node", "--import", "./preload.js", "index.js"], cwd=action,
                env=env, stderr=subprocess.PIPE, universal_newlines=True,
                timeout=60)
            self.assertEqual(p.stderr, "stop here")
            with open(env["TEST_ARGS"]) as f:
                return json.load(f)

    def servers(self, value):
        args = self.run_action(dns_server=value)
        return [args[i + 1] for i, a in enumerate(args) if a == "--dns-server"]

    def test_not_set(self):
        self.assertNotIn("--dns-server", self.run_action())
        self.assertEqual(self.servers(" \n,"), [])

    def test_one_server(self):
        self.assertEqual(self.servers("1.1.1.1"), ["1.1.1.1"])

    def test_one_server_per_line_in_order(self):
        self.assertEqual(self.servers("8.8.8.8\n1.1.1.1\n"), ["8.8.8.8", "1.1.1.1"])

    def test_servers_on_one_line(self):
        self.assertEqual(self.servers("1.1.1.1, 8.8.8.8  9.9.9.9"),
                         ["1.1.1.1", "8.8.8.8", "9.9.9.9"])

    def test_declared_in_action_yml(self):
        with open(os.path.join(ROOT, "action.yml"), encoding="utf-8") as f:
            self.assertIn("\n  dns-server:\n", f.read())


if __name__ == "__main__":
    unittest.main()
