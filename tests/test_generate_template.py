import os
import shutil
import subprocess
import tempfile
import unittest

TPL = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                   ".github", "tpl", "generate.tpl.yml")
STEP = "- name: Bake sync methods from the builder release index"


def bake_step(text, os_name, index_dir, step=STEP):
    """The shell body of the bake step (or another one), de-indented, with the template
    variable filled in and the index cache moved to index_dir (the step
    itself writes /tmp/relindex). The block ends, as a YAML block scalar
    does, at the first non-blank line indented no deeper than `run:`."""
    lines = text.splitlines()
    start = next(i for i, line in enumerate(lines) if line.strip() == step)
    run = lines[start + 1]
    if run.strip() != "run: |":
        raise AssertionError("bake step has no 'run: |' block")
    run_indent = len(run) - len(run.lstrip())
    body = []
    for line in lines[start + 2:]:
        if line.strip() and len(line) - len(line.lstrip()) <= run_indent:
            break
        body.append(line)
    indent = min(len(line) - len(line.lstrip())
                 for line in body if line.strip())
    script = "\n".join(line[indent:] for line in body) + "\n"
    return (script.replace("{{VM_OS_NAME}}", os_name)
            .replace("/tmp/relindex", index_dir))


class BakeStepExtractionTest(unittest.TestCase):
    def test_missing_run_block_is_rejected(self):
        text = "      " + STEP + "\n        run: echo ok\n"
        with self.assertRaisesRegex(AssertionError, "no 'run: \\|' block"):
            bake_step(text, "plan9", "relindex")

    def test_block_ends_at_the_next_step(self):
        text = ("      " + STEP + "\n"
                "        run: |\n"
                "\n"
                "          echo ok\n"
                "      - uses: actions/checkout@v7\n")
        script = bake_step(text, "plan9", "relindex")
        self.assertEqual(script.strip(), "echo ok")


INDEX_201 = """{"os": "plan9", "releases": [
 {"tag": "11554", "release": "11554", "arch": "x86_64", "sync": "9p",
  "shutdown": "fshalt", "desktop": false, "build": false},
 {"tag": "11952", "release": "11952", "arch": "x86_64", "sync": "9p",
  "shutdown": "fshalt", "desktop": false, "build": true},
 {"tag": "12000", "release": "12000", "arch": "x86_64", "sync": "9p",
  "shutdown": "fshalt", "desktop": false}
]}
"""


@unittest.skipUnless(shutil.which("bash") and shutil.which("jq"),
                     "needs bash and jq, as on the ubuntu runner")
class BakeStepPinTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.tmp)
        # Relative to the step's working directory (self.tmp), so a
        # temporary path with spaces never reaches the shell source.
        self.index_dir = os.path.join(self.tmp, "relindex")
        os.makedirs(self.index_dir)
        # Pre-seeded cache: the step never reaches the network for these.
        self.index("2.0.1", INDEX_201)
        # A release cut before the index asset existed: the step's curl
        # failure leaves an empty cache file.
        self.index("2.0.0", "")
        with open(TPL, encoding="utf-8") as f:
            script = bake_step(f.read(), "plan9", "relindex")
        self.script = os.path.join(self.tmp, "step.sh")
        with open(self.script, "w", newline="\n") as f:
            f.write(script)
        os.makedirs(os.path.join(self.tmp, "conf"))
        self.conf("default.release", "DEFAULT_RELEASE=11952\n")

    def index(self, builder, text):
        with open(os.path.join(self.index_dir, builder + ".json"), "w",
                  newline="\n") as f:
            f.write(text)

    def conf(self, tag, text):
        with open(os.path.join(self.tmp, "conf", tag + ".conf"), "w",
                  newline="\n") as f:
            f.write(text)

    def pin(self, tag, builder, sync="old"):
        self.conf(tag, 'BUILDER_VERSION=%s\nVM_SYNC_METHODS="%s"\n'
                  % (builder, sync))

    def read(self, tag):
        with open(os.path.join(self.tmp, "conf", tag + ".conf")) as f:
            return f.read()

    def run_step(self):
        # bash -e is what a run: block without shell: gets on ubuntu.
        return subprocess.run(["bash", "-e", self.script], cwd=self.tmp,
                              capture_output=True, text=True)

    def test_pin_to_release_that_did_not_build_the_tag_fails(self):
        self.pin("11554", "2.0.1")
        self.pin("11952", "2.0.1")
        r = self.run_step()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("::error file=conf/11554.conf::11554: v2.0.1 does not "
                      "ship plan9-11554", r.stdout)
        # The bad pin is not baked from the release that lacks its image...
        self.assertEqual(self.read("11554"),
                         'BUILDER_VERSION=2.0.1\nVM_SYNC_METHODS="old"\n')
        # ...and the other confs are still baked before the step fails.
        self.assertIn('VM_SYNC_METHODS="9p"', self.read("11952"))
        self.assertIn('VM_SHUTDOWN_CMD="fshalt"', self.read("11952"))

    def test_all_bad_pins_are_reported(self):
        self.index("2.0.1", INDEX_201.replace('"build": true',
                                              '"build": false'))
        self.pin("11554", "2.0.1")
        self.pin("11952", "2.0.1")
        self.pin("12000", "2.0.1")
        r = self.run_step()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(r.stdout.count("::error file="), 2)
        for tag in ("11554", "11952"):
            self.assertIn("::error file=conf/%s.conf::" % tag, r.stdout)
            self.assertIn('VM_SYNC_METHODS="old"', self.read(tag))
        self.assertIn('VM_SYNC_METHODS="9p"', self.read("12000"))

    def test_only_boolean_false_rejects_a_pin(self):
        for value in ("null", '"false"', "0", "true", "false"):
            with self.subTest(value=value):
                self.index("2.0.1", INDEX_201.replace(
                    '"build": false', '"build": ' + value))
                self.pin("11554", "2.0.1")
                r = self.run_step()
                rejected = value == "false"
                self.assertEqual(r.returncode, int(rejected),
                                 r.stdout + r.stderr)
                self.assertEqual("::error" in r.stdout, rejected)
                self.assertIn('VM_SYNC_METHODS="%s"'
                              % ("old" if rejected else "9p"),
                              self.read("11554"))

    def test_variant_tags_are_matched_exactly(self):
        self.index("2.0.1", """{"releases": [
          {"tag": "15.1", "build": false},
          {"tag": "15.1-aarch64", "arch": "aarch64", "build": true,
           "sync": "scp", "shutdown": "halt"},
          {"tag": "15.1-xfce", "desktop": true, "build": true,
           "sync": "rsync", "shutdown": "poweroff"}]}""")
        self.pin("15.1-aarch64", "2.0.1")
        self.pin("15.1-xfce", "2.0.1")
        r = self.run_step()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("::error", r.stdout)
        self.assertIn('VM_SYNC_METHODS="scp"', self.read("15.1-aarch64"))
        self.assertIn('VM_SYNC_METHODS="rsync"', self.read("15.1-xfce"))

    def test_pin_to_release_that_built_the_tag_is_baked(self):
        self.pin("11952", "2.0.1")
        r = self.run_step()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("::error", r.stdout)
        self.assertIn('VM_SYNC_METHODS="9p"', self.read("11952"))

    def test_entry_without_build_key_counts_as_built(self):
        self.pin("12000", "2.0.1")
        r = self.run_step()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('VM_SYNC_METHODS="9p"', self.read("12000"))

    def test_release_without_index_is_left_as_is(self):
        self.pin("11554", "2.0.0", sync="9p")
        r = self.run_step()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.read("11554"),
                         'BUILDER_VERSION=2.0.0\nVM_SYNC_METHODS="9p"\n')

    def test_malformed_index_is_left_as_is(self):
        # An HTML error page or a truncated download in the cache: the
        # check cannot read the index, so the conf keeps its old values
        # exactly as before this check existed.
        for body in ("<html>Bad Gateway</html>\n", '{"releases":[',
                     '{"releases":42}'):
            with self.subTest(body=body):
                self.index("2.0.1", body)
                self.pin("11554", "2.0.1")
                r = self.run_step()
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertNotIn("::error", r.stdout)
                self.assertEqual(self.read("11554"),
                                 'BUILDER_VERSION=2.0.1\n'
                                 'VM_SYNC_METHODS="old"\n')

    def test_tag_missing_from_index_is_left_as_is(self):
        self.pin("9999", "2.0.1")
        r = self.run_step()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("no sync for tag 9999", r.stdout)


if __name__ == "__main__":
    unittest.main()
