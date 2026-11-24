import importlib.util
import os
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BRAND = ROOT / "apps" / "web" / "public" / "brand"
sys.path.insert(0, str(ROOT / "tools" / "brand"))
import eyegen  # noqa: E402

_spec = importlib.util.spec_from_file_location("brand_build", ROOT / "tools" / "brand" / "build.py")
build = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(build)


class GeneratedIcons(unittest.TestCase):
    def test_committed_icons_match_the_generator(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name, kind, palette, seed, profile in build.SET:
                os.makedirs(os.path.join(tmp, os.path.dirname(name)), exist_ok=True)
                build.compose(name, kind, palette, seed, profile, tmp)
                fresh = Path(tmp, name + ".svg").read_text()
                committed = (BRAND / (name + ".svg")).read_text()
                self.assertEqual(fresh, committed, f"{name}.svg differs; run tools/brand/build.py")

    def test_every_icon_is_well_formed_and_animated(self):
        for path in sorted(BRAND.rglob("*.svg")):
            with self.subTest(path.name):
                root = ET.parse(path).getroot()
                self.assertEqual(root.get("viewBox"), "0 0 512 512")
                self.assertIn("animate", path.read_text())

    def test_every_loop_has_a_pupil_reaction_and_ends_at_rest(self):
        for seed in range(20):
            frames = eyegen.Timeline(seed, 1200, (10, 80, 30)).build()
            self.assertTrue(any(f.s.pr != 1.0 for f in frames), seed)
            self.assertEqual(frames[-1].s, eyegen.REST)
            times = [f.t for f in frames]
            self.assertEqual(times, sorted(times))

    def test_blinks_are_fast(self):
        frames = eyegen.Timeline(3, 1200, (10, 80, 30)).build()
        closes = [b.t - a.t for a, b in zip(frames, frames[1:]) if b.s.ot == 0.0 and a.s.ot != 0.0]
        self.assertTrue(closes)
        self.assertTrue(all(d <= 0.08 for d in closes))

    def test_the_lid_thins_on_the_side_the_iris_touches(self):
        def top_bottom(state):
            lid, sclera = eyegen.paths(state, 11)
            lt = float(lid.split("C")[1].split()[1])
            st = float(sclera.split("C")[1].split()[1])
            return st - lt
        rest = top_bottom(eyegen.REST)
        up = top_bottom(eyegen.State(0, -eyegen.DY_MAX))
        down = top_bottom(eyegen.State(0, eyegen.DY_MAX))
        self.assertLess(up, rest)
        self.assertGreater(down, rest)


if __name__ == "__main__":
    unittest.main()
