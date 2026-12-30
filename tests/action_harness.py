import json
import os
import shutil
import subprocess
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# index.js runs up to the anyvm.py call that starts the VM. These stubs stand
# in for the packages and the download; every command is recorded instead of
# run, and the anyvm.py call fails, which ends the run.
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
  fs.appendFileSync(process.env.TEST_CALLS, JSON.stringify([cmd, ...args]) + '\\n');
  if (cmd !== 'python3') return 0;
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
Object.defineProperty(process, 'platform', { value: '%s' });
"""


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="ascii", newline="\n") as f:
        f.write(text)


def run_action(inputs=None, confs=("1.0",), default="1.0", stubs=None,
               platform="linux", runner="self-hosted", error="stop here"):
    """Run the action with these inputs and conf files; return the commands it
    runs, the anyvm.py call that starts the VM last. stubs replaces some of
    STUBS; error is the message the run has to end with."""
    with tempfile.TemporaryDirectory() as tmp:
        action = os.path.join(tmp, "action")
        os.mkdir(action)
        shutil.copy(os.path.join(ROOT, "index.js"), action)
        write(os.path.join(action, "package.json"), '{"type": "module"}')
        write(os.path.join(action, "preload.js"), PRELOAD % platform)
        write(os.path.join(action, "conf", "default.release.conf"),
              "DEFAULT_RELEASE=%s\n" % default)
        for name in confs:
            write(os.path.join(action, "conf", name + ".conf"),
                  "BUILDER_VERSION=2.0.0\nANYVM_VERSION=0.8.0\n")
        for name, text in {**STUBS, **(stubs or {})}.items():
            package = os.path.join(action, "node_modules", "@actions", name)
            write(os.path.join(package, "package.json"),
                  '{"type": "module", "main": "index.js"}')
            write(os.path.join(package, "index.js"), text)
        # index.js really creates and clears its cache folders: keep all of
        # them in tmp, and take no INPUT_* or kind of runner from outside.
        env = {k: v for k, v in os.environ.items()
               if not k.upper().startswith("INPUT_")}
        env.update(HOME=tmp, USERPROFILE=tmp, TMPDIR=tmp, TEMP=tmp, TMP=tmp,
                   TEST_CALLS=os.path.join(tmp, "calls"),
                   INPUT_OSNAME="testos", RUNNER_ENVIRONMENT=runner)
        env["INPUT_CACHE-DIR"] = os.path.join(tmp, "cache")
        for name, value in (inputs or {}).items():
            env["INPUT_" + name.upper()] = value
        p = subprocess.run(
            ["node", "--import", "./preload.js", "index.js"], cwd=action,
            env=env, stderr=subprocess.PIPE, universal_newlines=True,
            timeout=60)
        if p.stderr != error or p.returncode != 1:
            raise AssertionError(p.stderr)
        with open(env["TEST_CALLS"]) as f:
            return [json.loads(line) for line in f]
