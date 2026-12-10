"""P2.3: the query builder, on ten sample issues (FR-RET-07, FR-RET-10, FR-RET-11)."""

from issuescout.indexing.sparse import sparse_query_vector, term_index
from issuescout.retrieval.query import build_query, match_paths

TEMPLATE_BUG = """Crash when saving a dataset
<!-- Please fill in the sections below -->
#### Describe the bug
A clear and concise description of what the bug is.
Saving fails with `Dataset.save_as`.

#### To Reproduce
![screenshot](https://example.com/a.png)

#### Expected behavior
The file is written.
- [x] I searched existing issues
"""

TRACEBACK = """TypeError in MultiValue
```
Traceback (most recent call last):
  File "/usr/lib/python3.8/site-packages/pydicom/multival.py", line 62, in __init__
    self._list.append(type_constructor(x))
  File "/usr/lib/python3.8/site-packages/pydicom/valuerep.py", line 700, in __new__
    raise TypeError("Could not convert value")
TypeError: Could not convert value
```
"""


# 1
def test_template_headings_comments_images_and_checkboxes_are_removed() -> None:
    text = build_query(TEMPLATE_BUG).text
    for noise in ("Describe the bug", "To Reproduce", "Expected behavior", "<!--", "![", "[x]"):
        assert noise not in text
    assert "A clear and concise" not in text
    assert "Saving fails" in text and "The file is written." in text


# 2
def test_stack_frames_give_paths_functions_and_the_error() -> None:
    q = build_query(TRACEBACK)
    assert "/usr/lib/python3.8/site-packages/pydicom/multival.py" in q.paths
    assert "__init__" in q.identifiers and "__new__" in q.identifiers
    assert "TypeError: Could not convert value" in q.errors


# 3
def test_code_blocks_are_not_cleaned() -> None:
    q = build_query("Title\n```python\n# Description:\nx = 1  <b>\n```\n")
    assert "# Description:" in q.text


# 4
def test_a_named_file_path_is_extracted() -> None:
    q = build_query("Bug in pvlib/temperature.py\nThe fuentes function is wrong.")
    assert q.paths == ("pvlib/temperature.py",)


# 5
def test_identifiers_in_prose_are_extracted() -> None:
    q = build_query(
        "Problem\nCalling `load_only` on SchemaOpts or getAttr() fails in _bind_to_schema"
    )
    assert {"load_only", "SchemaOpts", "getAttr", "_bind_to_schema"} <= set(q.identifiers)


# 6
def test_quoted_error_strings_are_extracted() -> None:
    q = build_query('Oops\nIt prints "unable to parse the header" and exits with ValueError')
    assert "unable to parse the header" in q.errors
    assert "ValueError" in q.errors


# 7
def test_plain_prose_has_no_clues() -> None:
    q = build_query("The docs are confusing\nI could not work out how to install it.")
    assert q.paths == () and q.errors == () and q.identifiers == ()
    assert not q.mentions_tests


# 8
def test_mentioning_tests_is_noticed() -> None:
    assert build_query("Flaky\ntest_retry fails on CI").mentions_tests
    assert build_query("Flaky\nThe tests hang").mentions_tests
    assert not build_query("Latest release\nThe contest page is slow").mentions_tests


# 9
def test_a_long_issue_keeps_title_start_and_the_end_of_the_stack_trace() -> None:
    issue = "My title\n" + "word " * 1000 + "\n" + TRACEBACK.split("\n", 1)[1]
    text = build_query(issue).text
    assert text.startswith("My title\n")
    assert "TypeError: Could not convert value" in text
    assert len(text) < 2600
    assert len(build_query(issue).keyword_text) > 4000  # keyword search still reads it all


# 10
def test_an_issue_that_is_only_template_noise_keeps_its_original_text() -> None:
    assert build_query("## Description").text == "## Description"


def test_installed_and_partial_paths_match_repository_files() -> None:
    repo = [
        "pydicom/multival.py",
        "src/pkg/io.py",
        "a/__init__.py",
        "b/__init__.py",
        "c/__init__.py",
        "d/__init__.py",
    ]
    assert match_paths(["/usr/lib/site-packages/pydicom/multival.py"], repo) == [
        "pydicom/multival.py"
    ]
    assert match_paths(["pkg/io.py"], repo) == ["src/pkg/io.py"]
    assert match_paths(["io.py"], repo) == ["src/pkg/io.py"]
    assert match_paths(["__init__.py"], repo) == []  # too ambiguous to mean anything
    assert match_paths(["nothing/here.py"], repo) == []


def test_clue_terms_weigh_more_in_keyword_search() -> None:
    indices, values = sparse_query_vector("slow retry loop", None, "retry", 2.0)
    weights = dict(zip(indices, values, strict=True))
    assert weights[term_index("retry")] == 2.0
    assert weights[term_index("slow")] == 1.0
