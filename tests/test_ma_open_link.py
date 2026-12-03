"""Ссылки объявлений в Mini App открываются ровно один раз (аудит 2026-12).

Один путь: <a href="https://…"> → app.js interceptExternalLinks → tg.openLink с общим
дебаунсом. Экраны свои click-обработчики на внешние ссылки не вешают.
"""
import re
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent / "web-app" / "js"


def test_screens_do_not_call_openlink_on_anchors():
    # openLink допустим только в scout.js (там <a> без href, role=button) и самом tg.js/app.js
    for p in ROOT.rglob("*.js"):
        if p.name in ("tg.js", "app.js", "scout.js"):
            continue
        assert "openLink" not in p.read_text(encoding="utf-8"), f"{p.name}: свой путь открытия ссылки"


def test_no_window_open_outside_tg():
    for p in ROOT.rglob("*.js"):
        if p.name == "tg.js":
            continue
        assert "window.open" not in p.read_text(encoding="utf-8"), p.name


def test_interceptor_registered_once():
    src = (ROOT / "app.js").read_text(encoding="utf-8")
    assert len(re.findall(r"interceptExternalLinks\(\)", src)) == 2  # объявление + вызов в main


@pytest.mark.skipif(not shutil.which("node"), reason="нужен node")
def test_debounce_is_global_not_per_url(tmp_path):
    js = tmp_path / "t.mjs"
    js.write_text(f"""
globalThis.window = {{ open: (u) => (globalThis.calls ||= []).push(u) }};
const m = await import({str((ROOT / 'tg.js').as_uri())!r});
const r = [m.openLink('https://a', 10000), m.openLink('https://a', 10300),
           m.openLink('https://b', 10600), m.openLink('https://a', 12100)];
console.log(JSON.stringify([r, globalThis.calls]));
""", encoding="utf-8")
    out = subprocess.run(["node", str(js)], capture_output=True, text=True, check=True).stdout.strip()
    assert out == '[[true,false,false,true],["https://a","https://a"]]'
