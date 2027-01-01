"""Host-side tests for app.py (check: python3 -m pytest -q src/test_app.py).

Stubs the container-only deps (pilmoji, cairosvg) and chdirs into src/ before
`import app`, so app's relative templates/ static/ templates.json paths resolve
here and no stray dirs land in the worktree.
"""
import json
import os
import re
import sys
import types
from pathlib import Path

import pytest

os.chdir(Path(__file__).resolve().parent)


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
from app import parse_input, pacific_today  # noqa: E402
from fastapi import HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402


def _windowed(fn):
    """Call fn() between two pacific_today() reads so a midnight rollover can't flake."""
    before = pacific_today()
    result = fn()
    after = pacific_today()
    return result, {before, after}


class TestPacificToday:
    def test_format_is_m_slash_d_slash_yyyy(self):
        assert re.fullmatch(r"\d{1,2}/\d{1,2}/\d{4}", pacific_today())


class TestParseInputDate:
    def test_client_supplied_date_is_discarded(self):
        items = json.dumps([{"text": "{{ date }}", "quantity": 1}])
        labels, window = _windowed(lambda: parse_input(items, {"date": "1/1/1999"}))
        assert labels[0] in window
        assert labels[0] != "1/1/1999"

    def test_server_date_injected_when_absent(self):
        items = json.dumps([{"text": "TUBE {{ date }}", "quantity": 2}])
        labels, window = _windowed(lambda: parse_input(items))
        assert len(labels) == 2
        for label in labels:
            assert label in {f"TUBE {d}" for d in window}

    def test_other_variables_still_substituted(self):
        items = json.dumps([{"text": "{{ name }} {{ date }}", "quantity": 1}])
        labels, window = _windowed(lambda: parse_input(items, {"name": "CSF"}))
        assert labels[0] in {f"CSF {d}" for d in window}


class TestIndexTodayFeed:
    def test_index_route_feeds_pacific_today_into_template_context(self):
        # The editor's read-only date field is seeded from the `today` Jinja
        # var in the index route (index.html). Spy on TemplateResponse to
        # capture the context — reverting `"today": today` in the route
        # fails this test.
        seen = {}
        orig = app.templates.TemplateResponse

        def spy(request, name, context, **kwargs):
            seen["context"] = context
            return orig(request, name, context, **kwargs)

        app.templates.TemplateResponse = spy
        try:
            resp, window = _windowed(lambda: TestClient(app.app).get("/"))
        finally:
            app.templates.TemplateResponse = orig
        assert resp.status_code == 200
        assert seen["context"]["today"] in window


class TestIndexSamplePlaceholders:
    def test_default_samples_keep_literal_placeholders(self):
        # The default sample items in index.html must survive Jinja rendering
        # with their `{{ id }}` / `{{ date }}` placeholders intact (escaped as
        # `{{ '{{' }} … {{ '}}' }}`). The route context has neither `id` nor
        # `date`, so unescaped placeholders render as empty strings.
        resp = TestClient(app.app).get("/")
        assert resp.status_code == 200
        assert "{{ id }}" in resp.text
        assert "{{ date }}" in resp.text


class TestMaxLabelChars:
    def test_label_at_cap_is_allowed(self):
        items = json.dumps([{"text": "A" * app.MAX_LABEL_CHARS, "quantity": 1}])
        labels = parse_input(items)
        assert len(labels) == 1
        assert len(labels[0]) == app.MAX_LABEL_CHARS

    def test_label_over_cap_is_rejected(self):
        items = json.dumps([{"text": "A" * (app.MAX_LABEL_CHARS + 1), "quantity": 1}])
        with pytest.raises(HTTPException) as exc:
            parse_input(items)
        assert exc.value.status_code == 400

    def test_variable_amplification_is_rejected(self):
        # Tiny literal, but a client-supplied variable value pushes the
        # post-substitution label over the cap — the raw-input hole.
        items = json.dumps([{"text": "{{ big }}", "quantity": 1}])
        with pytest.raises(HTTPException) as exc:
            parse_input(items, {"big": "B" * (app.MAX_LABEL_CHARS + 1)})
        assert exc.value.status_code == 400

    def test_preview_over_cap_returns_400(self):
        client = TestClient(app.app)
        resp = client.post(
            "/preview",
            data={
                "label_data": json.dumps(
                    [{"text": "A" * (app.MAX_LABEL_CHARS + 1), "quantity": 1}]
                ),
                "font_size": "24",
                "bold": "true",
                "rows": "2",
                "columns": "2",
                "font_family": "DejaVuSans",
                "variables": "{}",
            },
        )
        assert resp.status_code == 400


class TestPreview:
    def test_preview_smoke(self):
        client = TestClient(app.app)
        resp = client.post(
            "/preview",
            data={
                "label_data": json.dumps([{"text": "hello {{ date }}", "quantity": 1}]),
                "font_size": "24",
                "bold": "true",
                "rows": "2",
                "columns": "2",
                "font_family": "DejaVuSans",
                "variables": "{}",
            },
        )
        assert resp.status_code == 200
        urls = resp.json()["preview_urls"]
        assert urls and all(u.startswith("data:image/png;base64,") for u in urls)


class TestQuantityNormalization:
    """Issue #991: after any edit x-model leaves item.quantity as a string, and
    the server correctly 400s on it. Every send site must therefore serialize
    normalizedItems() (int quantity, clamped 1–300) instead of the raw items."""

    @staticmethod
    def _html():
        return (Path(__file__).resolve().parent / "templates" / "index.html").read_text()

    def test_quantity_input_uses_x_model_number(self):
        html = self._html()
        m = re.search(r'<input type="number" x-model(\.number)?="item\.quantity"', html)
        assert m, "quantity input not found in template"
        assert m.group(1) == ".number", "quantity input must use x-model.number"

    def test_send_sites_use_normalized_items(self):
        html = self._html()
        # Raw item serialization must not remain at any label_data send site.
        assert "formData.append('label_data', JSON.stringify(this.items))" not in html
        assert 'x-model="JSON.stringify(items)"' not in html
        # All three send sites go through normalizedItems().
        assert 'x-model="JSON.stringify(normalizedItems())"' in html
        assert html.count("formData.append('label_data', JSON.stringify(this.normalizedItems()))") == 2
        # The coercion helper exists.
        assert "normalizedItems()" in html
