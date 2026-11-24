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
                variants = [name] + ([name + "-static"] if build.is_favicon(name) else [])
                build.compose(name, kind, palette, seed, profile, tmp)
                if build.is_favicon(name):
                    build.compose(name, kind, palette, seed, profile, tmp, static=True)
                for variant in variants:
                    fresh = Path(tmp, variant + ".svg").read_text()
                    committed = (BRAND / (variant + ".svg")).read_text()
                    self.assertEqual(fresh, committed, f"{variant}.svg differs; run tools/brand/build.py")
        expected = {f"{name}.svg" for name, *_ in build.SET}
        expected |= {f"{name}-static.svg" for name, *_ in build.SET if build.is_favicon(name)}
        committed = {path.relative_to(BRAND).as_posix() for path in BRAND.rglob("*.svg")}
        self.assertEqual(committed, expected)

    def test_animated_icons_animate_and_static_ones_do_not(self):
        for path in sorted(BRAND.rglob("*.svg")):
            with self.subTest(path.name):
                root = ET.parse(path).getroot()
                self.assertEqual(root.get("viewBox"), "0 0 512 512")
                if path.stem.endswith("-static"):
                    self.assertNotIn("<animate", path.read_text())
                else:
                    self.assertIn("<animate", path.read_text())

    def test_every_icon_marks_the_eye_parts(self):
        ns = "{http://www.w3.org/2000/svg}"
        for path in sorted(BRAND.rglob("*.svg")):
            with self.subTest(path.name):
                root = ET.parse(path).getroot()
                parts = {el.get("data-part"): el for el in root.iter() if el.get("data-part")}
                self.assertEqual(set(parts), {"eye", "lid", "sclera", "iris", "pupil"})
                self.assertIn(parts["eye"].get("data-thickness"), {"11", "12"})
                self.assertEqual(parts["lid"].tag, ns + "path")
                self.assertEqual(parts["sclera"].tag, ns + "path")
                self.assertEqual(parts["iris"].tag, ns + "g")
                self.assertEqual(parts["pupil"].tag, ns + "circle")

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
