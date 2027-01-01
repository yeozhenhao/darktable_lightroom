# SPDX-License-Identifier: GPL-3.0-or-later

import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "mcp"))
import review


class TestReview(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name).resolve()
        for name in ("a 1.ARW", "b.dng", "skip.jpg", "a 1.ARW.xmp"):
            (self.folder / name).touch()
        (self.folder / "nested").mkdir()
        (self.folder / "nested" / "c.nef").touch()
        self.gui = Mock()
        self.gui.request.side_effect = self.render
        self.selected = self.folder
        self.session = review.Review(self.gui)
        self.call("list_raws")
        self.gui.request.reset_mock()
        self.args = {"filename": "a 1.ARW", "imgid": 1, "note": "bright sky",
                     "scores": dict.fromkeys(review.DIMENSIONS, 3.8)}

    def render(self, command, path=None, imgid=0, changes=None, *, stars=None, export=False):
        if command == "folder":
            return self.selected
        if command == "finish":
            return {"sidecar": str(path) + ".xmp", "png": path.stem + ".png" if export else None}
        if command == "edit":
            imgid += 1
        return {"imgid": imgid or 1, "settings": dict.fromkeys(review.LIMITS, 0)}, b"preview"

    def call(self, name, **args):
        result = self.session.call(name, args)
        return json.loads(result["content"][0]["text"])

    def test_folder_scope(self):
        page = self.call("list_raws")
        self.assertEqual([p["filename"] for p in page["photos"]], ["a 1.ARW", "b.dng"])
        for name in ("../b.dng", "skip.jpg", "nested/c.nef", str(self.folder / "b.dng")):
            with self.assertRaises(ValueError):
                self.call("preview_photo", filename=name)
        self.gui.request.assert_called_once_with("folder")

    def test_folder_changes_keep_photos_separate(self):
        self.call("preview_photo", filename="a 1.ARW")
        self.call("review_photo", **self.args, adjustments={"contrast": 0.1})
        self.selected = self.folder / "nested"
        (self.selected / "a 1.ARW").touch()
        self.assertEqual(self.call("list_raws")["folder"], str(self.selected))
        with self.assertRaises(ValueError):
            self.call("preview_photo", filename="b.dng")
        with self.assertRaises(ValueError):
            self.call("review_photo", **self.args)
        self.assertEqual(self.call("preview_photo", filename="a 1.ARW")["edits_left"], 2)
        self.selected = self.folder
        self.call("list_raws")
        self.assertEqual(self.call("preview_photo", filename="a 1.ARW")["edits_left"], 1)

    def test_missing_selection_clears_previous_listing(self):
        self.selected = Path()
        with self.assertRaises(ValueError):
            self.call("list_raws")
        with self.assertRaises(ValueError):
            self.call("preview_photo", filename="a 1.ARW")

    def test_only_score_a_current_preview(self):
        with self.assertRaises(ValueError):
            self.call("review_photo", **self.args)
        self.call("preview_photo", filename="a 1.ARW")
        self.call("preview_photo", filename="b.dng")
        with self.assertRaises(ValueError):
            self.call("review_photo", **self.args)

    def test_validation_precedes_edits(self):
        self.call("preview_photo", filename="a 1.ARW")
        for value in (-0.1, 5.1, 3.81, "4", True, float("nan")):
            with self.assertRaises(ValueError):
                self.call("review_photo", **{**self.args, "scores": dict(self.args["scores"], overall=value)})
        for scores in ({}, {"overall": 3.8}, dict(self.args["scores"], extra=4)):
            with self.assertRaises(ValueError):
                self.call("review_photo", **{**self.args, "scores": scores})
        for changes in (None, {}, {"contrast": 0}, {"saturation": 1}, {"action": "global/quit"}):
            with self.assertRaises(ValueError):
                self.call("review_photo", **self.args, adjustments=changes)
        self.assertEqual(self.gui.request.call_count, 1)

    def test_two_edits_then_best_version(self):
        self.call("preview_photo", filename="a 1.ARW")
        first = self.call("review_photo", **self.args, adjustments={"exposure_ev": -0.3})
        self.assertEqual(first["edits_left"], 1)
        with self.assertRaises(ValueError):
            self.call("review_photo", **self.args, adjustments={"exposure_ev": -0.3})
        self.args["imgid"] = first["imgid"]
        self.args["scores"] = dict(self.args["scores"], overall=4.2)
        second = self.call("review_photo", **self.args, adjustments={"contrast": 0.05})
        self.assertEqual(second["edits_left"], 0)
        self.call("preview_photo", filename="a 1.ARW")
        self.args["imgid"] = second["imgid"]
        self.args["scores"] = dict(self.args["scores"], overall=4.0)
        with self.assertRaises(ValueError):
            self.call("review_photo", **self.args, adjustments={"contrast": 0.1})
        final = self.call("review_photo", **self.args)
        self.assertEqual(len(final["history"]), 3)
        self.assertEqual(final["scores"]["overall"], 4.2)
        self.gui.request.assert_called_with("finish", self.folder / "a 1.ARW", first["imgid"],
                                            stars=4, export=True)
        with self.assertRaises(ValueError):
            self.call("review_photo", **self.args)
        self.assertEqual(self.call("preview_photo", filename="b.dng")["edits_left"], 2)

    def test_tie_keeps_original(self):
        self.call("preview_photo", filename="a 1.ARW")
        first = self.call("review_photo", **self.args, adjustments={"contrast": 0.05})
        self.args["imgid"] = first["imgid"]
        final = self.call("review_photo", **self.args)
        self.assertEqual(final["imgid"], 1)
        self.assertTrue(final["finished"])
        self.assertEqual(self.call("list_raws")["photos"][0]["overall"], 3.8)

    def test_whole_stars_and_strict_export_threshold(self):
        for score, stars, export in [(0, 0, False), (0.9, 0, False), (1.9, 1, False),
                                     (2.9, 2, False), (3.0, 3, False), (3.9, 3, False),
                                     (4.0, 4, False), (4.1, 4, True), (4.9, 4, True), (5, 5, True)]:
            with self.subTest(score=score):
                self.session = review.Review(self.gui)
                self.call("list_raws")
                self.call("preview_photo", filename="a 1.ARW")
                self.args["scores"]["overall"] = score
                final = self.call("review_photo", **self.args)
                self.assertEqual(final["stars"], stars)
                self.assertEqual(bool(final["png"]), export)
                self.gui.request.assert_called_with("finish", self.folder / "a 1.ARW", 1,
                                                    stars=stars, export=export)

    def test_png_never_overwrites_an_existing_file(self):
        source = self.folder / "export.png"
        with patch.object(Path, "home", return_value=self.folder):
            source.write_bytes(b"first")
            original = review.save_png(source, "photo")
            source.write_bytes(b"second")
            copy = review.save_png(source, "photo")
        self.assertEqual(original, self.folder / "Pictures" / "darktable" / "photo.png")
        self.assertEqual(copy.name, "photo_01.png")
        self.assertEqual(original.read_bytes(), b"first")
        self.assertEqual(copy.read_bytes(), b"second")

    def test_sidecar_must_contain_the_winning_rating(self):
        path = self.folder / "a 1.ARW.xmp"
        path.write_text('<doc xmlns:xmp="http://ns.adobe.com/xap/1.0/" xmp:Rating="4"/>')
        review.check_sidecar(path, 4)
        with patch.object(review.time, "monotonic", side_effect=[0, 1, 11]), patch.object(review.time, "sleep"):
            with self.assertRaisesRegex(ValueError, "could not verify 3 stars"):
                review.check_sidecar(path, 3)

    def test_failed_finish_can_be_retried(self):
        self.call("preview_photo", filename="a 1.ARW")
        self.args["scores"]["overall"] = 4.1
        self.gui.request.side_effect = ValueError("PNG export failed")
        with self.assertRaisesRegex(ValueError, "PNG export failed"):
            self.call("review_photo", **self.args)
        self.gui.request.side_effect = self.render
        final = self.call("review_photo", **self.args)
        self.assertTrue(final["finished"])
        self.assertIsNotNone(final["png"])
        self.assertEqual(len(final["history"]), 1)

    def test_failed_export_cannot_bypass_limit(self):
        self.call("preview_photo", filename="a 1.ARW")
        self.gui.request.side_effect = ValueError("preview export failed")
        with self.assertRaisesRegex(ValueError, "export failed"):
            self.call("review_photo", **self.args, adjustments={"shadows": 0.1})
        self.gui.request.side_effect = self.render
        with self.assertRaisesRegex(ValueError, "stale preview"):
            self.call("review_photo", **self.args)
        self.assertEqual(self.call("preview_photo", filename="a 1.ARW")["edits_left"], 1)

    def test_preview_strips_metadata_and_limits_dimensions(self):
        jpeg = self.folder / "preview.jpg"
        exif = b"\xff\xe1\x00\x0bExif\x00\x00GPS"
        profile = b"\xff\xe2\x00\x05ICC"
        frame = b"\xff\xc0\x00\x08\x08\x02\x00\x05\x00\x03"
        scan = b"\xff\xda\x00\x02\xff\xd9"
        jpeg.write_bytes(b"\xff\xd8" + exif + profile + frame + scan)
        self.assertEqual(review.preview_bytes(jpeg), b"\xff\xd8" + profile + frame + scan)
        jpeg.write_bytes(b"\xff\xd8" + frame.replace(b"\x05\x00", b"\x05\x01") + scan)
        with self.assertRaisesRegex(ValueError, "oversized"):
            review.preview_bytes(jpeg)

    def test_stdio(self):
        messages = [{"jsonrpc": "2.0", "id": 1, "method": "initialize"},
                    {"jsonrpc": "2.0", "method": "notifications/initialized"},
                    {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                    {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
                     "params": {"name": "list_raws", "arguments": {"folder": str(self.folder)}}}]
        data = "\n".join(map(json.dumps, messages)) + "\n"
        result = subprocess.check_output([sys.executable, review.__file__, "--attach", "--configdir", self.folder],
                                         input=data, text=True)
        replies = [json.loads(line) for line in result.splitlines()]
        self.assertEqual([r["id"] for r in replies], [1, 2, 3])
        self.assertEqual(replies[1]["result"]["tools"], review.TOOLS)
        self.assertTrue(replies[2]["result"]["isError"])


if __name__ == "__main__":
    unittest.main()
