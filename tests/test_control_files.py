from cmfgen_viewer.model.control_files import control_occurrences, tokenize_control
from cmfgen_viewer.model.editor import control_file_warnings


def test_control_tokens_preserve_source_spans_and_normalize_keys():
    contents = (
        "! 0 [LSTAR]\r\n  1.0D+5   [lstar] ! luminosity\r\n# 2 [LSTAR]\r\n3 [LSTAR]\r\n"
    )
    rows = tokenize_control(contents)
    assert [row.key for row in rows] == ["LSTAR", "LSTAR"]
    assert len(control_occurrences(contents)["LSTAR"]) == 2
    lines = contents.splitlines(keepends=True)
    row = rows[0]
    assert row.source_key == "lstar"
    assert lines[row.line_index][row.key_start:row.key_end] == "lstar"
    line = lines[row.line_index]
    lines[row.line_index] = line[: row.value_start] + "2.0D+5" + line[row.value_end :]
    assert "".join(lines) == contents.replace("1.0D+5", "2.0D+5")
    assert any(
        "Duplicate control keys: LSTAR (2/4)" in warning
        for warning in control_file_warnings(contents)
    )


def test_text_after_a_key_without_comment_marker_is_ignored_like_cmfgen():
    contents = " 45,45,67       [NV_ISF]   restored: N V at the core\n0.04 [VCORE] !Core\n"
    rows = tokenize_control(contents)
    assert [(row.key, row.value, row.comment) for row in rows] == [
        ("NV_ISF", "45,45,67", "restored: N V at the core"), ("VCORE", "0.04", "Core")]
    line = contents.splitlines(keepends=True)[0]
    assert line[rows[0].value_start:rows[0].value_end] == "45,45,67"
