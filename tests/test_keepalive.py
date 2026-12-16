"""
Regresión de la segunda muerte del monitor (nov-2026):
- el commit keepalive del digest debe producirse SIEMPRE
- main.py no debe usar la réplica embebida de Turso
- los tiers siguen el cron programado, no la hora real de arranque
- el reintento tras un 429 conserva el timeframe

Ejecutar: pytest tests/test_keepalive.py -v
"""
import os
import re
import shutil
import subprocess
import sys
from datetime import datetime
from unittest.mock import MagicMock, patch

import pytest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import config
import database
import digest
from database import TrendsDatabase
from main import should_scan_country

WORKFLOW = os.path.join(ROOT, ".github", "workflows", "trends_monitor.yml")


def _workflow():
    yaml = pytest.importorskip("yaml")
    with open(WORKFLOW, encoding="utf-8") as f:
        return yaml.safe_load(f)


def _step(name_prefix):
    steps = _workflow()["jobs"]["scrape-and-export"]["steps"]
    return next(s for s in steps if s.get("name", "").startswith(name_prefix))


def _find_bash():
    """En Windows 'bash' puede ser el lanzador de WSL: usar el de Git."""
    if os.name != "nt":
        return shutil.which("bash")
    git = shutil.which("git")
    if not git:
        return None
    base = os.path.dirname(os.path.dirname(git))
    for cand in (os.path.join(base, "bin", "bash.exe"),
                 os.path.join(os.path.dirname(base), "bin", "bash.exe")):
        if os.path.exists(cand):
            return cand
    return None


class TestKeepaliveCommit:
    """Ejecuta el script real del workflow contra un remoto local."""

    @pytest.fixture
    def repo(self, tmp_path):
        bash = _find_bash()
        if not bash:
            pytest.skip("bash no disponible")

        def git(*args, cwd):
            return subprocess.run(["git", *args], cwd=cwd, check=True,
                                  capture_output=True, text=True).stdout.strip()

        remote, work = tmp_path / "remote.git", tmp_path / "work"
        git("init", "-q", "--bare", "-b", "main", str(remote), cwd=tmp_path)
        git("clone", "-q", str(remote), str(work), cwd=tmp_path)
        git("config", "user.name", "t", cwd=work)
        git("config", "user.email", "t@t", cwd=work)
        (work / "README.md").write_text("estado\n")
        (work / "country_tiers.json").write_text("{}\n")
        (work / "otro.md").write_text("trackeado\n")
        git("add", ".", cwd=work)
        git("commit", "-qm", "init", cwd=work)
        git("push", "-q", "origin", "HEAD:main", cwd=work)

        def run():
            script = _step("Commit status")["run"]
            proc = subprocess.run([bash, "-e", "-c", script], cwd=work,
                                  capture_output=True, text=True)
            count = int(git("rev-list", "--count", "main", cwd=remote))
            return proc, count

        return work, run

    def test_commits_with_readme_change(self, repo):
        work, run = repo
        (work / "README.md").write_text("estado nuevo\n")
        proc, count = run()
        assert proc.returncode == 0, proc.stderr
        assert count == 2

    def test_commits_with_dirty_tracked_file(self, repo):
        """Caso 1 de nov-2026: un fichero trackeado modificado rompía el rebase."""
        work, run = repo
        (work / "README.md").write_text("estado nuevo\n")
        (work / "otro.md").write_text("modificado sin commitear\n")
        proc, count = run()
        assert proc.returncode == 0, proc.stderr
        assert count == 2

    def test_commits_without_changes(self, repo):
        """Caso 2 de nov-2026: sin cambios no había commit y el run salía verde."""
        _, run = repo
        proc, count = run()
        assert proc.returncode == 0, proc.stderr
        assert count == 2

    def test_runs_even_if_digest_fails(self):
        assert "!cancelled()" in _step("Commit status")["if"]

    def test_readme_updated_in_degraded_mode(self, tmp_path, monkeypatch):
        """digest.main() actualiza el README aunque Turso no esté disponible."""
        monkeypatch.setattr(digest.TrendsDatabase, "connect", lambda *a, **k: False)
        monkeypatch.setattr(digest, "__file__", str(tmp_path / "digest.py"))
        monkeypatch.setattr(sys, "argv", ["digest.py"])
        monkeypatch.delenv("SLACK_WEBHOOK_URL", raising=False)
        readme = tmp_path / "README.md"
        readme.write_text(f"{digest.DASHBOARD_START}\nviejo\n{digest.DASHBOARD_END}\n",
                          encoding="utf-8")
        digest.main()
        content = readme.read_text(encoding="utf-8")
        assert "viejo" not in content
        assert "Modo degradado" in content

    def test_reports_not_tracked(self):
        with open(os.path.join(ROOT, ".gitignore"), encoding="utf-8") as f:
            assert "reports/" in f.read().split()


class TestSchedule:
    """Cada cron del workflow tiene su grupo y su slot."""

    def test_every_cron_is_mapped(self):
        wf = _workflow()
        crons = {c["cron"] for c in wf[True]["schedule"]}  # YAML: 'on' → True
        script = wf["jobs"]["determine-group"]["steps"][0]["run"]
        mapped = dict(re.findall(r'"([\d ,*]+)"\)\s+(GROUP=\w+;\s+SLOT=\w*)', script))
        assert set(mapped) == crons
        pairs = set()
        for cron, target in mapped.items():
            group, slot = re.match(r"GROUP=(\w+);\s+SLOT=(\w*)", target).groups()
            if group == "digest":
                continue
            assert slot == ("am" if int(cron.split()[1]) < 12 else "pm"), cron
            pairs.add((group, slot))
        assert pairs == {(g, s) for g in config.COUNTRY_GROUPS for s in ("am", "pm")}

    def test_delayed_morning_run_still_scans_medium_and_low(self):
        tiers = {"tiers": {"TH": "medium", "JP": "low"}}
        late = datetime(2026, 1, 3, 14, 4)  # cron de 07:15 arrancado a las 14:04
        assert should_scan_country("TH", tiers, late, "am")[0] is True
        assert should_scan_country("JP", tiers, late, "am")[0] is True
        assert should_scan_country("TH", tiers, late)[0] is False  # sin slot: por hora

    def test_afternoon_run_crossing_midnight_skips_medium(self):
        tiers = {"tiers": {"TH": "medium"}}
        crossed = datetime(2026, 1, 3, 0, 30)  # cron de 19:15 arrancado a las 00:30
        assert should_scan_country("TH", tiers, crossed, "pm")[0] is False


class TestTursoRemote:

    def test_main_never_uses_embedded_replica(self):
        for name in ("main.py", "digest.py", "weekly_report.py"):
            with open(os.path.join(ROOT, name), encoding="utf-8") as f:
                calls = re.findall(r"\bdb\.connect\((.*?)\)", f.read())
            assert calls and all(c == "remote_only=True" for c in calls), name

    @pytest.fixture
    def remote(self, monkeypatch):
        fake = MagicMock()
        fake.connect.side_effect = lambda *a, **k: MagicMock()
        monkeypatch.setitem(sys.modules, "libsql", fake)
        monkeypatch.setattr(config, "TURSO_DATABASE_URL", "libsql://x")
        monkeypatch.setattr(config, "TURSO_AUTH_TOKEN", "t")
        db = TrendsDatabase()
        assert db.connect(remote_only=True)
        return db, fake

    def test_reopens_after_idle(self, remote):
        db, fake = remote
        first = db.conn
        assert db.conn is first
        with patch.object(database.time, "monotonic",
                          return_value=database.time.monotonic() + 200):
            assert db.conn is not first
        assert fake.connect.call_count == 2

    def test_reopens_after_failed_insert(self, remote):
        db, _ = remote
        first = db.conn
        first.execute.side_effect = RuntimeError("stream not found")
        item = MagicMock(data_type="queries_top", title="x")
        with pytest.raises(RuntimeError):
            db.insert_trends([item], run_group="group_1")
        assert db.conn is not first


def test_retry_after_429_keeps_timeframe():
    """Los términos localizados (24h) no deben reintentarse con 4h."""
    with patch("trends_scraper.TrendReq") as req, patch("time.sleep"):
        from trends_scraper import TrendsScraper
        scraper = TrendsScraper()
        fetch = MagicMock(side_effect=[Exception("429"), "ok"])
        assert scraper._fetch_with_retry(fetch, term="t", geo="MX", timeframe="now 1-d") == "ok"
        assert req.return_value.build_payload.call_args.kwargs["timeframe"] == "now 1-d"
