"""Infil renamed its build headings (seen live 2026-11-29): "Early game build" -> "Multiplayer early-game build",
"Endgame build" -> "Multiplayer endgame build", and a Warzone build now sits above them. The parser read none of them,
so every gun failed as "<slug>:infil" for ten days. These tests run on pages saved from the live site that day and
keep the old layout green too."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "scripts"))
import mw4_parse as P  # noqa: E402
import refresh as R  # noqa: E402

FIX = os.path.join(HERE, "fixtures")


def lines(name):
    with open(os.path.join(FIX, name), encoding="utf-8") as f:
        return P.html_lines(f.read())


class NewInfilLayout(unittest.TestCase):
    def test_page_with_both_multiplayer_builds_is_valid(self):
        i = P.parse_infil(lines("infil-20261129-m4.html"))
        self.assertTrue(i["valid"])
        self.assertEqual(i["checked"], "2026-11-24")

    def test_early_game_build_is_the_multiplayer_one(self):
        e = P.parse_infil(lines("infil-20261129-m4.html"))["early"]
        self.assertEqual([p[:2] for p in e["parts"]][:2], [["Muzzle", "FSS IS300"], ["Optic", "Slimline Elite"]])
        self.assertEqual(e["complete_level"], 14)

    def test_endgame_build_is_the_multiplayer_one_not_the_warzone_one(self):
        g = P.parse_infil(lines("infil-20261129-m4.html"))["endgame"]
        names = [p[1] for p in g["parts"]]
        self.assertIn("FSS IS300", names)
        self.assertNotIn("Hurricane Grip", names)   # a Warzone-build part
        self.assertEqual(g["complete_level"], 22)

    def test_page_without_early_build_is_valid_and_has_none(self):
        i = P.parse_infil(lines("infil-20261129-oden-no-early.html"))
        self.assertTrue(i["valid"])
        self.assertIsNone(i["early"])
        self.assertIsNotNone(i["endgame"])

    def test_parts_without_published_levels_parse_with_no_level_never_a_guess(self):
        """Infil leaves the level out when its sources disagree (csg-35, cronen-osprey): the part is still a part."""
        i = P.parse_infil(lines("infil-20261129-csg-35-no-levels.html"))
        self.assertTrue(i["valid"])
        self.assertEqual([p[:2] for p in i["endgame"]["parts"]][:2],
                         [["Muzzle", "EXP Forage-Hvy"], ["Stock", "XRK Slight Stock"]])
        self.assertEqual({p[2] for p in i["endgame"]["parts"]}, {None})
        self.assertIsNone(i["endgame"]["complete_level"])
        self.assertIsNone(i["early"])

    def test_old_layout_still_parses(self):
        i = P.parse_infil(lines("infil-live-m4.html"))
        self.assertTrue(i["valid"])
        self.assertEqual(i["early"]["complete_level"], 14)

    def test_heading_present_but_parts_unreadable_is_a_failure_not_an_absence(self):
        with open(os.path.join(FIX, "infil-20261129-m4.html"), encoding="utf-8") as f:
            damaged = f.read().replace("Weapon Lvl ", "Weapon Level ")
        self.assertFalse(P.parse_infil(P.html_lines(damaged))["valid"])

    def test_a_new_rename_is_still_loud(self):
        with open(os.path.join(FIX, "infil-20261129-m4.html"), encoding="utf-8") as f:
            renamed = f.read().replace("Multiplayer endgame build", "MP final build") \
                .replace("Multiplayer early-game build", "MP starter build")
        self.assertFalse(P.parse_infil(P.html_lines(renamed))["valid"])

    def test_refresh_reports_no_infil_failure_for_the_new_layout(self):
        reg = [g for g in R.read_json(os.path.join(HERE, "..", "site", "data", "registry.json"), {})["guns"]
               if g["slug"] == "m4"]
        pg = {"codmunity": P.parse_codmunity(lines("codmunity-m4.html")),
              "infil": P.parse_infil(lines("infil-20261129-m4.html"))}
        out = R.build_data(reg, {"m4": pg}, {"guns": []}, "2026-11-29")
        self.assertEqual(out["failed"], [])
        self.assertEqual(out["data"]["guns"][0]["builds"]["early"]["complete_level"], 14)


if __name__ == "__main__":
    unittest.main()
