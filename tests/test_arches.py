import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from action_harness import ROOT, run_action, write
from test_generate_template import bake_step

sys.path.insert(0, ROOT)
import bump

BASH = shutil.which("bash")


def read(*path):
    with open(os.path.join(ROOT, *path), encoding="utf-8") as f:
        return f.read()


def generate_arches():
    """The arches besides x86_64: ARCHES in generate.tpl.yml."""
    return re.search(r'^ +ARCHES="([^"]+)"$',
                     read(".github", "tpl", "generate.tpl.yml"),
                     re.M).group(1).split()


class ArchListTest(unittest.TestCase):
    """The arches are written down in several files. One that is missing from
    any of them is taken for a part of the release name there."""

    def setUp(self):
        self.arches = generate_arches()
        self.test_tpl = read(".github", "tpl", "test.tpl.yml")

    def test_netbsd_powerpc_and_alpha_are_known(self):
        self.assertIn("powerpc", self.arches)
        self.assertIn("alpha", self.arches)

    def test_test_matrices(self):
        lists = re.findall(r"^ +arch: \[(.+)\]$", self.test_tpl, re.M)
        self.assertEqual(len(lists), 4)
        for text in lists:
            self.assertEqual(sorted(re.findall(r'"([^"]*)"', text)),
                             sorted(self.arches + [""]))

    def test_only_aarch64_runs_on_the_arm_runner(self):
        blocks = re.findall(r"^ +arch: \[.+?^ +runs-on:", self.test_tpl,
                            re.M | re.S)
        self.assertEqual(len(blocks), 4)
        for block in blocks:
            excluded = re.findall(
                r'- runs: "ubuntu-26.04-arm"\n +arch: "([^"]*)"', block)
            self.assertEqual(sorted(excluded + ["aarch64"]),
                             sorted(self.arches + [""]))

    def test_default_release_job(self):
        lists = re.findall(r'^ +ARCHES="([^"]+)"$', self.test_tpl, re.M)
        self.assertEqual([text.split() for text in lists], [self.arches])

    def test_bump(self):
        for arch in self.arches:
            self.assertEqual(bump._strip_arch("1.0-" + arch), "1.0")

    @unittest.skipUnless(BASH, "needs bash")
    def test_readme_release_list(self):
        sed = re.search(r"\| (sed 's/-\\\(aarch64.+?//')",
                        read(".github", "workflows", "readme.yml")).group(1)
        names = "".join("1-%s\n" % arch for arch in self.arches)
        out = subprocess.run([BASH, "-c", sed], input=names.encode(),
                             stdout=subprocess.PIPE, check=True).stdout
        self.assertEqual(out.decode().split(), ["1"] * len(self.arches))


@unittest.skipUnless(shutil.which("node"), "needs node")
class ActionArchTest(unittest.TestCase):
    def qemu_packages(self, arch):
        calls = run_action({"arch": arch}, confs=["1.0-" + arch])
        install = next(c for c in calls if c[:3] == ["sudo", "apt-get", "install"])
        return [p for p in install if p.startswith("qemu-system-")]

    def test_powerpc_package(self):
        self.assertIn("qemu-system-ppc", self.qemu_packages("powerpc"))

    def test_alpha_package(self):
        self.assertIn("qemu-system-misc", self.qemu_packages("alpha"))

    def test_inherited_inputs_are_ignored(self):
        with mock.patch.dict(os.environ, {"INPUT_ARCH": "alpha",
                                          "INPUT_CACHE-DIR": "outside"}):
            start = run_action()[-1]
        self.assertNotIn("--arch", start)
        self.assertNotIn("outside", start)

    def test_partial_release_selects_the_requested_arch(self):
        start = run_action({"release": "11", "arch": "powerpc"},
                           ["11.0-powerpc", "11.1-powerpc", "11.2-powerpc64",
                            "11.3-alpha"])[-1]
        self.assertEqual(start[start.index("--release") + 1], "11.1")
        self.assertEqual(start[start.index("--arch") + 1], "powerpc")

    def test_partial_release_ignores_other_arches(self):
        for arch in generate_arches():
            calls = run_action({"release": "1"}, confs=["1.0", "1.1-" + arch])
            start = calls[-1]
            self.assertEqual(start[start.index("--release") + 1], "1.0", arch)


@unittest.skipUnless(shutil.which("bash") and shutil.which("jq"),
                     "needs bash and jq, as on the ubuntu runner")
class GeneratedMatrixTest(unittest.TestCase):
    CONFS = {"11.0": "rsync", "11.1": "rsync", "11.0-powerpc": "scp",
             "11.1-powerpc": "scp,nfs", "11.1-alpha": "rsync,scp"}

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        write(self.path("conf/default.release.conf"), "DEFAULT_RELEASE=11.1\n")
        write(self.path("conf/test.releases"), '"11.0", "11.1"\n')
        for name, sync in self.CONFS.items():
            write(self.path("conf/%s.conf" % name),
                  'VM_SYNC_METHODS="%s"\n' % sync)
        write(self.path(".github/data/datafile.ini"), "VM_OS_NAME=netbsd\n")

    def path(self, name):
        return os.path.join(self.tmp, *name.split("/"))

    def run_step(self, tpl, step):
        text = read(".github", "tpl", tpl).replace("      id: list\n", "")
        script = bake_step(text, "netbsd", "relindex", "- name: " + step)
        subprocess.run(["bash", "-e", "-c", script], cwd=self.tmp, check=True,
                       stdout=subprocess.DEVNULL,
                       env=dict(os.environ, GITHUB_OUTPUT=self.path("out")))

    def excluded(self, name):
        with open(self.path(".github/data/exclude-%s.txt" % name)) as f:
            found = re.findall(r'release: "(.+)"\n +arch: "?(\w*)', f.read())
        return {r + "-" + a for r, a in found if a in ("powerpc", "alpha")}

    def test_sync_matrices(self):
        self.run_step("generate.tpl.yml",
                      "Compute sync method map and missing-arch excludes")
        with open(self.path(".github/data/sync-map.json")) as f:
            methods = json.load(f)
        self.assertEqual(methods["powerpc"], ["scp", "nfs"])
        self.assertEqual(methods["alpha"], ["rsync", "scp"])
        self.assertEqual(methods["powerpc64"], [])
        self.assertEqual(self.excluded("missing"), {"11.0-alpha"})
        self.assertEqual(self.excluded("scp"), set())
        self.assertEqual(self.excluded("sshfs"),
                         {"11.0-powerpc", "11.1-powerpc", "11.1-alpha"})
        self.assertEqual(self.excluded("nfs"), {"11.0-powerpc", "11.1-alpha"})
        self.assertEqual(self.excluded("rsync"),
                         {"11.0-powerpc", "11.1-powerpc"})

    def test_default_release_matrix(self):
        self.run_step("test.tpl.yml", "List the arches of the default release")
        with open(self.path("out")) as f:
            self.assertEqual(f.read(),
                             'arches=["x86_64","powerpc","alpha"]\n')


if __name__ == "__main__":
    unittest.main()
