"""Article pictures (app/services/article_images.py) — file names and the option → GEN_ART fallback.

No network and no database: the master read, the SAP colour map and the bucket check are replaced.
"""
import pytest

from app.services import article_images as ai


def test_norm_gen_art():
    assert ai.norm_gen_art("000001110108453") == 1110108453
    assert ai.norm_gen_art(" 1134116526 ") == 1134116526
    assert ai.norm_gen_art(1130146594.0) == 1130146594
    for bad in ("", None, "abc", "11-22", "0", "1234567890123456789"):
        with pytest.raises(ai.ArticleImageError):
            ai.norm_gen_art(bad)


def test_file_names():
    # user's examples: 1134116526-D_BEG.jpg, 000001110108453-D_GRY.jpg, 1130146594.jpg
    assert ai.colour_files(1134116526, "d_beg") == ["1134116526-D_BEG.jpg", "000001134116526-D_BEG.jpg"]
    assert "000001110108453-D_GRY.jpg" in ai.colour_files(1110108453, "D_GRY")
    assert ai.generic_files(1130146594)[0] == "1130146594.jpg"
    assert ai.colour_files(1, "DARK ONION") == []            # a code with a space cannot be a file name
    assert ai.colour_files(1, "") == []


@pytest.fixture
def fake(monkeypatch):
    """GEN_ART 1134116526: master colours BLS_PNK + DP_BEG (new codes); SAP map D_BEG → DP_BEG,
    D_ONN → BLS_PNK; MC has 12 old codes (a big group). Files on the bucket are `files`."""
    files = set()
    masters = {1134116526: {"valid": True, "desc": "FROCK", "maj_cat": "IG_FROCK_HSR", "clrs": ["BLS_PNK", "DP_BEG"]},
               1130158473: {"valid": True, "desc": "SHIRT", "maj_cat": "JB_SHIRT_HS", "clrs": ["MC"]}}
    new_old = {"DP_BEG": ["D_BEG"], "BLS_PNK": ["D_ONN"], "MC": [f"M{i}" for i in range(12)]}
    old_new = {o: n for n, os in new_old.items() for o in os}
    ga_reads = []
    monkeypatch.setattr(ai, "_ga_cache", {})
    monkeypatch.setattr(ai, "_ga_old_cache", {})
    monkeypatch.setattr(ai, "_master", lambda ga: masters.get(ga, {"valid": False, "desc": None, "maj_cat": None, "clrs": []}))
    monkeypatch.setattr(ai, "colour_map", lambda fresh=False: (new_old, old_new, None))

    def ga_old(ga, fresh=False):
        ga_reads.append(ga)
        return ({"MC": ["M7"]} if ga == 1130158473 else {}), None
    monkeypatch.setattr(ai, "_ga_old_codes", ga_old)
    monkeypatch.setattr(ai, "exists_many", lambda names, fresh=False: {n: n in files for n in names})
    return files, ga_reads


def test_option_picture_under_old_colour_code(fake):
    files, _ = fake
    files.update({"1134116526-D_BEG.jpg", "1134116526-D_ONN.jpg", "1134116526.jpg"})
    r = ai.lookup("1134116526", "DP_BEG")
    assert r["match"] == "OPTION"
    assert [i["file"] for i in r["option"]] == ["1134116526-D_BEG.jpg"]
    # every picture of the GEN_ART comes too: the option's colour first, generic last
    assert [i["file"] for i in r["images"]] == ["1134116526-D_BEG.jpg", "1134116526-D_ONN.jpg", "1134116526.jpg"]
    assert r["images"][1]["clr"] == "BLS_PNK" and r["images"][-1]["kind"] == "GENERIC"


def test_old_code_given_as_clr_reads_as_new_colour(fake):
    files, _ = fake
    files.add("1134116526-D_BEG.jpg")
    r = ai.lookup("1134116526", "D_BEG")
    assert r["clr"] == "DP_BEG" and r["match"] == "OPTION"


def test_no_colour_picture_shows_every_picture_of_the_gen_art(fake):
    files, _ = fake
    files.update({"000001134116526-BLS_PNK.jpg", "1134116526.jpeg"})
    r = ai.lookup("1134116526", "DP_BEG")
    assert r["match"] == "GEN_ART" and r["valid"] is True and r["option"] == []
    assert [i["file"] for i in r["images"]] == ["000001134116526-BLS_PNK.jpg", "1134116526.jpeg"]


def test_nothing_on_the_site_and_unknown_gen_art(fake):
    r = ai.lookup("1134116526", "DP_BEG")
    assert r["match"] == "NONE" and r["valid"] is True
    r = ai.lookup("9999999999", "X")
    assert r["match"] == "NONE" and r["valid"] is False


def test_big_colour_group_uses_the_gen_art_own_codes(fake):
    files, ga_reads = fake
    files.add("1130158473-M7.jpg")
    r = ai.lookup("1130158473", "MC")
    assert ga_reads == [1130158473]
    assert r["match"] == "OPTION" and r["option"][0]["code"] == "M7"
    mc = next(c for c in r["colours"] if c["clr"] == "MC")
    assert mc["codes"] == ["MC", "M7"]                        # not the 12 old codes of the SAP map
