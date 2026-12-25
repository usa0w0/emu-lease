import os
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class InstallTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name)

    def install(self):
        return subprocess.run(
            [str(ROOT / "install.sh")],
            env=dict(os.environ, HOME=str(self.home)),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        ).returncode

    def test_links_and_can_be_repeated(self):
        for _ in range(2):
            self.assertEqual(self.install(), 0)
        self.assertTrue((self.home / ".local/bin/emu-lease").samefile(ROOT / "bin/emu-lease"))
        for agent in (".claude", ".copilot"):
            skill = self.home / agent / "skills/emu-lease/SKILL.md"
            self.assertTrue(skill.samefile(ROOT / "skills/emu-lease/SKILL.md"))

    def test_does_not_replace_other_files(self):
        other = self.home / ".claude/skills/emu-lease"
        other.mkdir(parents=True)
        self.assertEqual(self.install(), 1)
        self.assertEqual(list(other.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
