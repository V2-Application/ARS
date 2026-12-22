"""snowflake_sync._files_for_source — which exported CSVs each Snowflake target loads.

Event-triggered runs (listing.approved) name files `<base>_<session_code>.csv`;
report 90 went Partial on 24–26 Oct 2026 because the matcher only knew `<base>.csv`.
"""
import os

from app.services.snowflake_sync import _files_for_source

SESS = "20261026_183837_150"

# Report 90's nine targets: source_file -> what the 26 Oct event run wrote.
REPORT_90 = [
    "MSA_OP_CL_DETAIL", "MSA_OP_CL_GEN_CLR", "MSA_OP_CL_MAJ_CAT",
    "ARS_GRID_MJ", "ARS_GRID_MJ_MERGE_RNG_SEG", "ARS_GRID_MJ_M_YARN_02",
    "ARS_GRID_MJ_RNG_SEG", "ST_GEN_CLR", "ST_VAR_ART",
]


def _touch(d, *names):
    for n in names:
        (d / n).write_text("A,B\n1,2\n", encoding="utf-8")


def _names(paths):
    return [os.path.basename(p) for p in paths]


def test_event_run_each_source_gets_only_its_own_file(tmp_path):
    _touch(tmp_path, *(f"{s}_{SESS}.csv" for s in REPORT_90))
    for src in REPORT_90:
        got = _files_for_source(str(tmp_path), src, [], None, SESS)
        assert _names(got) == [f"{src}_{SESS}.csv"], src


def test_event_run_split_files_all_matched(tmp_path):
    _touch(tmp_path,
           f"ST_GEN_CLR_{SESS}_SEG-APP_DIV-KIDS.csv",
           f"ST_GEN_CLR_{SESS}_SEG-APP_DIV-MENS_part2.csv",
           f"ST_VAR_ART_{SESS}_part1.csv",
           f"ST_VAR_ART_{SESS}_part2.csv")
    assert _names(_files_for_source(str(tmp_path), "ST_GEN_CLR", [], None, SESS)) == [
        f"ST_GEN_CLR_{SESS}_SEG-APP_DIV-KIDS.csv",
        f"ST_GEN_CLR_{SESS}_SEG-APP_DIV-MENS_part2.csv"]
    assert _names(_files_for_source(str(tmp_path), "ST_VAR_ART", [], None, SESS)) == [
        f"ST_VAR_ART_{SESS}_part1.csv", f"ST_VAR_ART_{SESS}_part2.csv"]


def test_other_runs_tail_is_not_accepted(tmp_path):
    _touch(tmp_path, "ARS_GRID_MJ_20261024_141725_430.csv", f"ARS_GRID_MJ_{SESS}.csv")
    got = _files_for_source(str(tmp_path), "ARS_GRID_MJ", [], None, SESS)
    assert _names(got) == [f"ARS_GRID_MJ_{SESS}.csv"]


def test_manual_run_plain_names_still_match(tmp_path):
    _touch(tmp_path, "ARS_GRID_MJ.csv", "ARS_GRID_MJ_MERGE_RNG_SEG.csv")
    for sess in (None, "20261024_093918_248"):
        got = _files_for_source(str(tmp_path), "ARS_GRID_MJ", [], None, sess)
        assert _names(got) == ["ARS_GRID_MJ.csv"]


def test_without_session_code_suffixed_file_is_not_found(tmp_path):
    # The 24–26 Oct failure: no session code passed → "no exported file".
    _touch(tmp_path, f"ARS_GRID_MJ_{SESS}.csv")
    assert _files_for_source(str(tmp_path), "ARS_GRID_MJ", [], None, None) == []


def test_files_list_paths_are_used_too(tmp_path):
    _touch(tmp_path, f"MSA_OP_CL_DETAIL_{SESS}.csv")
    listed = [{"file": str(tmp_path / f"MSA_OP_CL_DETAIL_{SESS}.csv")}]
    got = _files_for_source(str(tmp_path / "elsewhere"), "MSA_OP_CL_DETAIL", listed, None, SESS)
    assert _names(got) == [f"MSA_OP_CL_DETAIL_{SESS}.csv"]
