"""
- Los logs de GitHub Actions son públicos: no deben contener nombres de apps.
- Un fallo de escritura en Sheets debe terminar el run en error.

Ejecuta run_monitor() completo con scraper, gspread y Turso simulados.
"""
import logging
import os
import sys
from unittest.mock import MagicMock

import gspread
import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import config
import main
from google_sheets_exporter import GoogleSheetsExporter
from trends_scraper import ScrapingResult, TrendData

APP = "zzsecretapp"


class FakeSheet:
    """Spreadsheet en memoria; `failures` = nº de escrituras que fallarán."""

    def __init__(self, failures=0, fail_reports=False):
        self.tabs, self.failures, self.fail_reports = {}, failures, fail_reports

    def worksheet(self, name):
        if name.startswith("Inf_"):
            if self.fail_reports:
                raise RuntimeError("APIError 503")
            if name not in self.tabs:
                raise gspread.exceptions.WorksheetNotFound(name)
        rows = self.tabs.setdefault(name, [])
        ws = MagicMock(row_count=10)

        def append(new, **_):
            if not name.startswith("Inf_") and self.failures > 0:
                self.failures -= 1
                raise RuntimeError("APIError 503")
            rows.extend(new)
        ws.append_rows.side_effect = append
        return ws

    def add_worksheet(self, title, **_):
        self.tabs[title] = []
        return self.worksheet(title)

    def worksheets(self):
        return []


@pytest.fixture
def run(monkeypatch, tmp_path, caplog):
    def _run(sheet):
        def connect(self):
            self.spreadsheet = sheet
            return True

        scraper = MagicMock()
        scraper.return_value.scrape_related_queries.side_effect = (
            lambda term, geo, name, timeframe=None: ScrapingResult(success=True, data=[
                TrendData("2026-12-16 10:00:00", term, geo, name, "queries_rising",
                          title, "100") for title in (f"{APP} apk", "zzfiltrado raro")]))
        monkeypatch.setattr(GoogleSheetsExporter, "connect", connect)
        monkeypatch.setattr(main, "TrendsScraper", scraper)
        db = MagicMock()
        db.return_value.connect.return_value = False
        monkeypatch.setattr(main, "TrendsDatabase", db)
        monkeypatch.setattr(main, "save_backup", lambda *a, **k: "")
        monkeypatch.setattr(main, "save_html_report", lambda r: "x.html")
        monkeypatch.setattr(main, "load_country_tiers", lambda: {})
        monkeypatch.setattr(config, "ENABLE_RSS_TRENDS", False)
        monkeypatch.setattr(config, "LOG_DIR", str(tmp_path))
        monkeypatch.setattr(config, "CURRENT_REGIONS", {"IN": "India"})
        caplog.set_level(logging.DEBUG)
        main.run_monitor(logging.getLogger("t"), group="group_1")
    return _run


ROWS = 2 * len(config.CURRENT_TERMS)


class TestPublicLogs:

    def test_no_titles_in_github_actions(self, run, caplog, monkeypatch):
        monkeypatch.setattr(config, "LOG_REPORT_CONTENT", False)
        sheet = FakeSheet()
        run(sheet)
        assert "zz" not in caplog.text.lower()
        assert any(t.startswith("Inf_") for t in sheet.tabs)  # sí llega a Sheets

    def test_report_still_shown_locally(self, run, caplog, monkeypatch):
        monkeypatch.setattr(config, "LOG_REPORT_CONTENT", True)
        run(FakeSheet())
        assert APP in caplog.text.lower()

    def test_artifact_excludes_reports(self):
        yaml = pytest.importorskip("yaml")
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        with open(os.path.join(root, ".github/workflows/trends_monitor.yml"),
                  encoding="utf-8") as f:
            steps = yaml.safe_load(f)["jobs"]["scrape-and-export"]["steps"]
        path = next(s for s in steps if "upload-artifact" in s.get("uses", ""))["with"]["path"]
        assert path.split() == ["logs/trends_*.log", "logs/metrics_*.json"]


class TestSheetsFailures:

    def test_healthy_run_does_not_exit(self, run):
        sheet = FakeSheet()
        run(sheet)
        assert len(sheet.tabs["Related_Queries_Rising"]) == ROWS

    def test_transient_failure_is_recovered(self, run):
        """Falla una escritura: el reintento final recupera las filas, sin duplicar."""
        sheet = FakeSheet(failures=1)
        run(sheet)
        assert len(sheet.tabs["Related_Queries_Rising"]) == ROWS

    def test_persistent_failure_exits_1(self, run, caplog):
        with pytest.raises(SystemExit) as e:
            run(FakeSheet(failures=999))
        assert e.value.code == 1
        assert f"{ROWS} filas NO se escribieron" in caplog.text

    def test_report_failure_exits_1(self, run):
        with pytest.raises(SystemExit) as e:
            run(FakeSheet(fail_reports=True))
        assert e.value.code == 1
