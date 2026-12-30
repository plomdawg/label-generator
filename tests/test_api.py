"""Host-side tests for /preview and /generate input validation (issue #143).

Every malformed request must return 400 (not 500); valid requests render as
before. Stubs the container-only deps (pilmoji, cairosvg) and chdirs into
src/ before `import app`, mirroring src/test_app.py.

Check: python3 -m pytest src/tests -q   (from services/label-generator/)
"""
import json
import os
import sys
import types
from pathlib import Path

import pytest

_SRC = Path(__file__).resolve().parent.parent
os.chdir(_SRC)
sys.path.insert(0, str(_SRC))  # pytest only adds this file's dir, not src/


class _FakePilmoji:
    def __init__(self, *args, **kwargs):
        pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def text(self, *args, **kwargs):
        pass


_pilmoji = types.ModuleType("pilmoji")
_pilmoji.Pilmoji = _FakePilmoji
sys.modules.setdefault("pilmoji", _pilmoji)
sys.modules.setdefault("cairosvg", types.ModuleType("cairosvg"))

import app  # noqa: E402
from app import load_templates, pacific_today, validate_request  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

client = TestClient(app.app)

VALID_LABEL_DATA = json.dumps([{"text": "Hello {{ name }}", "quantity": 2}])
VALID_VARIABLES = json.dumps({"name": "World"})


def _post(endpoint: str, **overrides):
    data = {
        "label_data": VALID_LABEL_DATA,
        "font_size": 24,
        "bold": "false",
        "rows": 2,
        "columns": 2,
        "font_family": "DejaVuSans",
        "variables": VALID_VARIABLES,
    }
    data.update(overrides)
    return client.post(endpoint, data=data)


@pytest.mark.parametrize(
    "overrides",
    [
        {"label_data": "not json"},  # invalid JSON
        {"label_data": json.dumps({"text": "x"})},  # object, not array
        {"label_data": json.dumps([])},  # empty array
        {"label_data": json.dumps([42])},  # item not a dict
        {"label_data": json.dumps([{"quantity": 1}])},  # missing text
        {"label_data": json.dumps([{"text": 5, "quantity": 1}])},  # text not str
        {"label_data": json.dumps([{"text": "a", "quantity": "2"}])},  # quantity not int
        {"label_data": json.dumps([{"text": "a", "quantity": True}])},  # quantity bool
        {"label_data": json.dumps([{"text": "a", "quantity": 0}])},  # quantity < 1
        {"variables": "not json"},  # invalid variables JSON
        {"variables": json.dumps([1, 2])},  # variables not an object
        {"rows": 0},  # rows below range
        {"rows": 21},  # rows above range
        {"columns": 0},  # columns below range
        {"columns": 11},  # columns above range
        {"font_family": "Arial"},  # font not in allowlist
    ],
)
@pytest.mark.parametrize("endpoint", ["/preview", "/generate"])
def test_malformed_input_returns_400(endpoint, overrides):
    resp = _post(endpoint, **overrides)
    assert resp.status_code == 400, (
        f"{endpoint} {overrides}: got {resp.status_code}: {resp.text[:200]}"
    )


def test_preview_valid_returns_200_with_pngs():
    resp = _post("/preview")
    assert resp.status_code == 200, resp.text[:200]
    body = resp.json()
    assert isinstance(body["preview_urls"], list) and body["preview_urls"]
    assert all(u.startswith("data:image/png;base64,") for u in body["preview_urls"])


def test_generate_valid_returns_200_with_pdf():
    resp = _post("/generate")
    assert resp.status_code == 200, resp.text[:200]
    assert resp.headers["content-type"].startswith("application/pdf")
    assert resp.content[:4] == b"%PDF"


def test_valid_request_with_date_placeholder_renders():
    label_data = json.dumps([{"text": "Baked {{ date }} for {{ name }}", "quantity": 1}])
    variables = json.dumps({"name": "x", "date": "1/1/2000"})
    resp = _post("/preview", label_data=label_data, variables=variables)
    assert resp.status_code == 200, resp.text[:200]


def test_validate_request_injects_server_date_and_discards_client_date():
    before = pacific_today()
    result = validate_request(
        json.dumps([{"text": "a", "quantity": 1}]),
        1,
        1,
        "DejaVuSans",
        json.dumps({"name": "x", "date": "1/1/2000"}),
    )
    after = pacific_today()
    assert result["name"] == "x"
    # Server date wins; windowed so a midnight rollover can't flake
    assert result["date"] in {before, after}


def test_load_templates_fallback_returns_default(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)  # no templates.json here -> fallback branch
    templates = load_templates()
    defaults = templates["samples"]["defaults"]
    assert defaults["bold"] is True  # was JS-literal `true` -> NameError
    assert defaults["font_size"] == 24
    assert defaults["rows"] == 10
    assert defaults["columns"] == 3
    assert defaults["font_family"] == "DejaVuSans"
    assert len(templates["samples"]["items"]) == 2
