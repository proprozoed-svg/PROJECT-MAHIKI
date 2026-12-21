"""Unit tests for tools/build_catalog.py. Run from the repo root: python3 -m unittest"""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
sys.path.insert(0, str(TOOLS))

import build_catalog as bc  # noqa: E402


def card(**overrides):
    base = {
        "id": "T-01", "name": "Test card", "area": "voice",
        "jarvis_version": "Says the thing.", "what_it_does": "Does a thing.",
        "real_world_today": "Nothing yet.", "maturity": 3, "local_doable": "Yes. On CPU.",
        "hardware": "Any laptop", "risks_and_safety": "Some risk.", "effort": "S",
        "sources": ["https://example.com/a"], "verified": "opened README",
    }
    base.update(overrides)
    return base


class StatusTests(unittest.TestCase):
    def test_opened_is_verified(self):
        self.assertEqual(bc.classify_verification("opened README"), "verified")
        self.assertEqual(bc.classify_verification("opened: Apple guide"), "verified")

    def test_partial_wins_over_opened(self):
        self.assertEqual(bc.classify_verification("opened (partial)"), "partial")
        self.assertEqual(bc.classify_verification("partly"), "partial")

    def test_not_opened_is_unverified(self):
        self.assertEqual(bc.classify_verification("not opened"), "unverified")
        self.assertEqual(bc.classify_verification("none (earlier source was unrelated)"), "unverified")
        self.assertEqual(bc.classify_verification("search-only"), "unverified")

    def test_corrected_fiction_design(self):
        self.assertEqual(bc.classify_verification("corrected"), "corrected")
        self.assertEqual(bc.classify_verification("fiction"), "fiction")
        self.assertEqual(bc.classify_verification("design_idea"), "design_idea")

    def test_lead_tier_wins(self):
        c = card(tier="lead", lead_reason="no page opened", verified="opened README")
        self.assertEqual(bc.card_status(c)[0], "lead")

    def test_status_field_used_only_when_known(self):
        self.assertEqual(bc.card_status(card(status="partial"))[0], "partial")
        # Free text in a status field (control_lead style) is not a status word.
        self.assertEqual(bc.card_status(card(status="superseded by CTRL-135"))[0], "verified")

    def test_no_verification_field_is_unverified(self):
        c = card()
        del c["verified"]
        self.assertEqual(bc.card_status(c)[0], "unverified")


class NormaliseTests(unittest.TestCase):
    def test_missing_id_is_dropped(self):
        c, problems = bc.normalise_card({"name": "x"}, "f.json")
        self.assertIsNone(c)
        self.assertTrue(any("'id'" in p for p in problems))

    def test_bad_maturity_and_effort_are_reported_not_fatal(self):
        c, problems = bc.normalise_card(card(maturity=9, effort="XL"), "f.json")
        self.assertIsNone(c["maturity"])
        self.assertEqual(c["effort"], "?")
        self.assertEqual(len(problems), 2)

    def test_javascript_links_are_not_clickable(self):
        sources = bc.as_sources(["javascript:alert(1)", "https://ok.example/x"])
        self.assertEqual(sources[0]["url"], "")
        self.assertEqual(sources[1]["url"], "https://ok.example/x")

    def test_fit_dict_and_string(self):
        rows, level = bc.as_fit({"rating": "high", "phase": "P1"})
        self.assertEqual(level, "high")
        self.assertIn(["phase", "P1"], rows)
        rows, level = bc.as_fit("Mac client")
        self.assertEqual((rows, level), ([["note", "Mac client"]], "unrated"))

    def test_local_level(self):
        self.assertEqual(bc.local_level("Yes. Runs locally"), "yes")
        self.assertEqual(bc.local_level("Partly. Needs a model"), "partly")
        self.assertEqual(bc.local_level("Not verified."), "no")
        self.assertEqual(bc.local_level("Process."), "other")

    def test_unknown_keys_go_under_more(self):
        c, _ = bc.normalise_card(card(local_test_plan="run X"), "f.json")
        self.assertEqual(c["more"], {"local_test_plan": "run X"})


class MergeTests(unittest.TestCase):
    def test_merges_two_files_and_sorts(self):
        a = [card(id="B-1", area="zeta"), card(id="A-1", area="alpha")]
        b = {"cards": [card(id="C-1", area="alpha")]}
        cards, report = bc.merge_cards([("a.json", a), ("b.json", b)])
        self.assertEqual([c["id"] for c in cards], ["A-1", "C-1", "B-1"])
        self.assertEqual(report["files"], {"a.json": 2, "b.json": 1})

    def test_duplicate_id_keeps_first_and_reports(self):
        cards, report = bc.merge_cards([
            ("a.json", [card(id="X", name="first")]),
            ("b.json", [card(id="X", name="second")]),
        ])
        self.assertEqual(len(cards), 1)
        self.assertEqual(cards[0]["name"], "first")
        self.assertEqual(len(report["duplicates"]), 1)

    def test_file_without_card_list_is_skipped(self):
        cards, report = bc.merge_cards([("odd.json", {"meta": {}})])
        self.assertEqual(cards, [])
        self.assertTrue(report["problems"])

    def test_summary_counts(self):
        cards, _ = bc.merge_cards([("a.json", [
            card(id="1"), card(id="2", tier="lead"), card(id="3", verified="not opened"),
        ])])
        s = bc.summarise(cards)
        self.assertEqual(s["total"], 3)
        self.assertEqual(s["not_confirmed"], 2)
        self.assertEqual(s["by_area"]["voice"]["total"], 3)


class HtmlTests(unittest.TestCase):
    def test_script_breakout_is_escaped(self):
        cards, _ = bc.merge_cards([("a.json", [card(name="</script><b>x</b>")])])
        html = bc.render_html(cards, {"generated": "now", "branches": [], "files": {}, "problems": 0, "problem_list": []})
        self.assertNotIn("</script><b>", html)
        self.assertEqual(html.count("</script>"), 1)
        self.assertNotIn("http://", html.split("<body>")[0].replace("https://", ""))

    def test_placeholder_replaced(self):
        html = bc.render_html([], {"generated": "now", "branches": [], "files": {}, "problems": 0, "problem_list": []})
        self.assertNotIn("/*__DATA__*/null", html)

    def test_no_external_resources(self):
        html = bc.render_html([], {"generated": "now", "branches": [], "files": {}, "problems": 0, "problem_list": []})
        for token in ('src="http', "href=\"http", "@import", "url(http"):
            self.assertNotIn(token, html)


class EndToEndTests(unittest.TestCase):
    def test_build_from_folder(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        src = tmp / "src"
        src.mkdir()
        (src / "one.json").write_text(json.dumps({"cards": [card(id="E-1")]}), encoding="utf-8")
        (src / "bad.json").write_text("{not json", encoding="utf-8")
        out = tmp / "out" / "catalog.html"
        rc = bc.main(["--source-dir", str(src), "--output", str(out)])
        self.assertEqual(rc, 0)
        html = out.read_text(encoding="utf-8")
        self.assertIn('"E-1"', html)
        self.assertIn("not valid JSON", html)  # the bad file is reported in the page data

    def test_empty_source_writes_nothing(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        out = tmp / "catalog.html"
        rc = bc.main(["--source-dir", str(tmp), "--output", str(out)])
        self.assertEqual(rc, 1)
        self.assertFalse(out.exists())


class GapTests(unittest.TestCase):
    def test_reads_gap_items(self):
        payload = {"mahiki_gap_list": {"items": [
            {"id": "G-01", "gap": "No kill switch", "severity": "High", "smallest_next_step": "land PR",
             "closest_card": "S-001, S-002"},
        ]}}
        gaps, problems = bc.extract_gaps(payload, "safety.json")
        self.assertEqual(problems, [])
        self.assertEqual(gaps[0]["severity"], "high")
        self.assertEqual(gaps[0]["closest"], ["S-001", "S-002"])

    def test_bad_gap_item_is_reported_and_dropped(self):
        payload = {"mahiki_gap_list": {"items": [{"gap": "no id"}, {"id": "G-2", "gap": "ok"}]}}
        gaps, problems = bc.extract_gaps(payload, "x.json")
        self.assertEqual([g["id"] for g in gaps], ["G-2"])
        self.assertEqual(len(problems), 1)

    def test_file_without_gap_list_gives_nothing(self):
        self.assertEqual(bc.extract_gaps([{"id": "A"}], "a.json"), ([], []))


class BuildMetaTests(unittest.TestCase):
    def test_folder_build_records_files_and_gaps(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp)
        src = tmp / "src"
        src.mkdir()
        (src / "one.json").write_text(json.dumps({
            "cards": [card(id="E-1")],
            "mahiki_gap_list": {"items": [{"id": "G-9", "gap": "gap text", "closest_card": "E-1"}]},
        }), encoding="utf-8")
        html, result = bc.build(src, fetch=False, branches=[])
        self.assertEqual(result["gaps"][0]["id"], "G-9")
        self.assertIn('"commit": null', html)
        self.assertIn('"file": "one.json"', html)


class LayoutCheckTests(unittest.TestCase):
    """Headless browser check at 390px and 820px. Skips when Playwright for Node is missing."""

    def test_search_and_filters_at_phone_and_tablet_widths(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node not installed")
        html = TOOLS.parent / "docs" / "features" / "catalog.html"
        if not html.exists():
            self.skipTest("catalog.html not built yet")
        check = TOOLS / "check_catalog_layout.js"
        probe = subprocess.run([node, "-e", "require('playwright')"], capture_output=True, text=True)
        if probe.returncode != 0:
            self.skipTest("playwright not available to node")
        result = subprocess.run([node, str(check), str(html)], capture_output=True, text=True, timeout=240)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)


if __name__ == "__main__":
    unittest.main()
