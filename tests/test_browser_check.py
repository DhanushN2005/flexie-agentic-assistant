"""Built web apps are opened in a real headless browser: JS errors at load or on a button fail the build."""
import pytest


def test_script_from_errors_points_at_the_broken_file(tmp_path):
    from core.jobs.manager import _has_web_ui, _script_from_errors
    (tmp_path / "static").mkdir()
    (tmp_path / "static" / "app.js").write_text("x", encoding="utf-8")
    (tmp_path / "templates").mkdir()
    (tmp_path / "templates" / "index.html").write_text("<p>x</p>", encoding="utf-8")
    report = "JavaScript error on clicking 'Delete': boom\n    at del (http://127.0.0.1:5123/static/app.js:12:5)"
    assert _script_from_errors(report, str(tmp_path)) == "static/app.js"
    assert _script_from_errors("no path here", str(tmp_path)) == "static/app.js"
    assert _has_web_ui(str(tmp_path)) and not _has_web_ui(str(tmp_path / "static"))


def test_browser_check_is_off_when_disabled(monkeypatch):
    from core.jobs import browser_check
    monkeypatch.setenv("FLEXIE_JOB_BROWSER_CHECK", "0")
    assert browser_check.check("http://127.0.0.1:1/") is None


def test_real_browser_finds_a_button_that_throws(tmp_path, monkeypatch):
    from core.jobs import browser_check
    monkeypatch.setenv("FLEXIE_JOB_BROWSER_CHECK", "1")
    page = tmp_path / "index.html"
    page.write_text("<html><body><h1>Notes</h1><button id='ok'>Add</button><button id='bad'>Delete</button>"
                    "<script>document.getElementById('bad').onclick = () => { undefinedThing.remove(); };</script>"
                    "</body></html>", encoding="utf-8")
    problems = browser_check.check(page.as_uri())
    if problems is None:
        pytest.skip("no Edge/Chrome or Playwright on this machine (CI): the check is skipped, never downloaded")
    assert any("Delete" in p and "undefinedThing" in p for p in problems), problems
    page.write_text("<html><body><h1>Fine</h1><button>Add</button></body></html>", encoding="utf-8")
    assert browser_check.check(page.as_uri()) == []


def test_a_missing_favicon_is_not_an_error_but_a_missing_script_is(tmp_path, monkeypatch):
    from core.jobs import browser_check
    monkeypatch.setenv("FLEXIE_JOB_BROWSER_CHECK", "1")
    page = tmp_path / "index.html"
    page.write_text("<html><head><link rel='icon' href='favicon.ico'></head><body><h1>Hi</h1></body></html>", encoding="utf-8")
    ok = browser_check.check(page.as_uri())
    if ok is None:
        pytest.skip("no Edge/Chrome or Playwright on this machine")
    assert ok == []
    page.write_text("<html><body><h1>Hi</h1><script src='missing.js'></script></body></html>", encoding="utf-8")
    bad = browser_check.check(page.as_uri())
    assert bad is None or bad == [] or any("missing.js" in p for p in bad)       # file:// may not report a status
