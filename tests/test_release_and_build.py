# -*- coding: utf-8 -*-
"""发布门禁与打包自检的回归测试（全部隔离在临时目录，不触碰真实 git 历史）。"""

from __future__ import annotations

import importlib.util
import os
import subprocess
import sys
import time
from types import SimpleNamespace

import netCDF4 as nc
import pytest


ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _load_script(name: str):
    """按文件路径加载 scripts/*.py，避免 scripts 目录不是包的问题。"""
    path = os.path.join(ROOT, "scripts", "%s.py" % name)
    mod_name = "_ncsight_test_%s" % name
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    spec = importlib.util.spec_from_file_location(mod_name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


build_exe = _load_script("build_exe")
release = _load_script("release")


# ==========================================================================
# build_exe.py
# ==========================================================================
class TestSelftestReport:
    def test_正常新报告通过(self, tmp_path):
        report = tmp_path / "selftest_report.txt"
        report.write_text("[OK  ] 依赖 numpy 1.0\n[OK  ] 主窗口构建\n", encoding="utf-8")
        res = build_exe.parse_selftest_report(str(report), min_mtime=time.time() - 5)
        assert res.ok is True
        assert res.n_ok == 2
        assert res.n_fail == 0

    def test_缺少报告失败(self, tmp_path):
        res = build_exe.parse_selftest_report(str(tmp_path / "missing.txt"), min_mtime=0)
        assert res.ok is False
        assert "未找到" in res.reason

    def test_旧报告不会假通过(self, tmp_path):
        report = tmp_path / "selftest_report.txt"
        report.write_text("[OK  ] 历史报告\n", encoding="utf-8")
        old = time.time() - 300
        os.utime(report, (old, old))
        res = build_exe.parse_selftest_report(str(report), min_mtime=time.time() - 10)
        assert res.ok is False
        assert "旧报告" in res.reason or "早于" in res.reason

    def test_报告含FAIL失败(self, tmp_path):
        report = tmp_path / "selftest_report.txt"
        report.write_text("[OK  ] 依赖\n[FAIL] 主窗口构建 RuntimeError\n", encoding="utf-8")
        res = build_exe.parse_selftest_report(str(report), min_mtime=0)
        assert res.ok is False
        assert res.n_fail == 1
        assert "[FAIL" in res.reason

    def test_空报告失败(self, tmp_path):
        report = tmp_path / "selftest_report.txt"
        report.write_text("", encoding="utf-8")
        res = build_exe.parse_selftest_report(str(report), min_mtime=0)
        assert res.ok is False


class TestRunSelftest:
    @staticmethod
    def _fake_subprocess(monkeypatch, handler):
        fake = SimpleNamespace(
            run=handler,
            TimeoutExpired=subprocess.TimeoutExpired,
            call=lambda *a, **k: 0,
        )
        monkeypatch.setattr(build_exe, "subprocess", fake)

    def _run_case(self, monkeypatch, mode, rc=0):
        seen = {}

        def fake_run(cmd, **kwargs):
            outdir = cmd[cmd.index("--outdir") + 1]
            sample = cmd[-1]
            seen["cmd"] = list(cmd)
            seen["outdir"] = outdir
            seen["sample"] = sample
            seen["sample_exists"] = os.path.isfile(sample)
            if os.path.isfile(sample):
                with nc.Dataset(sample) as ds:
                    seen["vars"] = set(ds.variables)
            report = os.path.join(outdir, "selftest_report.txt")
            if mode == "ok":
                with open(report, "w", encoding="utf-8") as fh:
                    fh.write("[OK  ] 依赖 numpy\n[OK  ] 主窗口构建\n")
            elif mode == "fail":
                with open(report, "w", encoding="utf-8") as fh:
                    fh.write("[OK  ] 依赖 numpy\n[FAIL] 主窗口构建 boom\n")
            elif mode == "old":
                with open(report, "w", encoding="utf-8") as fh:
                    fh.write("[OK  ] 依赖 numpy\n")
                old = time.time() - 300
                os.utime(report, (old, old))
            # mode == "missing" 时不写报告
            return SimpleNamespace(returncode=rc)

        self._fake_subprocess(monkeypatch, fake_run)
        res = build_exe.run_selftest("fake_selftest.exe", timeout=5)
        return res, seen

    def test_正常新报告返回通过并现场生成迷你nc后清理(self, monkeypatch):
        res, seen = self._run_case(monkeypatch, "ok", rc=0)
        assert res.ok is True
        assert res.n_ok == 2
        assert res.exit_code == 0
        assert seen["sample_exists"] is True
        assert {"lat", "lon", "sst"} <= seen["vars"]
        # 临时报告目录与迷你样本目录在结束后都应清理
        assert not os.path.exists(seen["outdir"])
        assert not os.path.exists(os.path.dirname(seen["sample"]))

    def test_无报告失败(self, monkeypatch):
        res, _seen = self._run_case(monkeypatch, "missing", rc=0)
        assert res.ok is False
        assert "未找到" in res.reason

    def test_报告含FAIL失败(self, monkeypatch):
        res, _seen = self._run_case(monkeypatch, "fail", rc=0)
        assert res.ok is False
        assert res.n_fail == 1

    def test_旧mtime报告失败(self, monkeypatch):
        res, _seen = self._run_case(monkeypatch, "old", rc=0)
        assert res.ok is False
        assert "早于" in res.reason or "旧报告" in res.reason

    def test_子进程非零退出码即使报告OK也失败(self, monkeypatch):
        res, _seen = self._run_case(monkeypatch, "ok", rc=3)
        assert res.ok is False
        assert res.exit_code == 3
        assert "退出码" in res.reason

    def test_超时失败(self, monkeypatch):
        def fake_run(cmd, **kwargs):
            raise subprocess.TimeoutExpired(cmd=cmd, timeout=kwargs.get("timeout", 1))

        self._fake_subprocess(monkeypatch, fake_run)
        res = build_exe.run_selftest("fake_selftest.exe", timeout=1)
        assert res.ok is False
        assert "超时" in res.reason

    def test_显式样本不存在失败(self, monkeypatch, tmp_path):
        called = {"n": 0}

        def fake_run(cmd, **kwargs):
            called["n"] += 1
            return SimpleNamespace(returncode=0)

        self._fake_subprocess(monkeypatch, fake_run)
        missing = tmp_path / "no_such.nc"
        res = build_exe.run_selftest("fake_selftest.exe", sample_path=str(missing))
        assert res.ok is False
        assert "不存在" in res.reason
        assert called["n"] == 0


class TestBuildExeMain:
    @staticmethod
    def _prepare(monkeypatch, tmp_path):
        app_out = tmp_path / "dist" / "NCSight"
        app_out.mkdir(parents=True)
        (app_out / "NCSight.exe").write_text("fake exe", encoding="utf-8")
        monkeypatch.setattr(build_exe, "ROOT", str(tmp_path))
        monkeypatch.setattr(build_exe, "DIST", str(tmp_path / "dist"))
        monkeypatch.setattr(build_exe, "BUILD", str(tmp_path / "build"))
        monkeypatch.setattr(build_exe, "APP_OUT", str(app_out))
        monkeypatch.setattr(build_exe, "venv_python", lambda: sys.executable)
        monkeypatch.setattr(build_exe, "using_build_env", lambda: True)
        monkeypatch.setattr(build_exe, "run", lambda *a, **k: 0)
        monkeypatch.setattr(build_exe, "summarize", lambda *a, **k: None)
        fake_proc = SimpleNamespace(returncode=0, stdout="6.0.0\n", stderr="")

        def fake_subprocess_run(cmd, **kwargs):
            return fake_proc

        monkeypatch.setattr(build_exe, "subprocess", SimpleNamespace(
            run=fake_subprocess_run,
            call=lambda *a, **k: 0,
            TimeoutExpired=subprocess.TimeoutExpired,
        ))
        return app_out

    def test_自检失败时退出码非0(self, monkeypatch, tmp_path):
        self._prepare(monkeypatch, tmp_path)
        res = build_exe.SelftestResult(False, n_ok=1, n_fail=1, reason="[FAIL] 主窗口 boom")
        monkeypatch.setattr(build_exe, "run_selftest", lambda *a, **k: res)
        rc = build_exe.main([])
        assert rc != 0
        assert rc == 1

    def test_自检报告缺失时退出码非0(self, monkeypatch, tmp_path):
        self._prepare(monkeypatch, tmp_path)
        res = build_exe.SelftestResult(False, reason="未找到自检报告")
        monkeypatch.setattr(build_exe, "run_selftest", lambda *a, **k: res)
        rc = build_exe.main([])
        assert rc != 0

    def test_自检正常通过返回0(self, monkeypatch, tmp_path):
        self._prepare(monkeypatch, tmp_path)
        res = build_exe.SelftestResult(True, n_ok=3, n_fail=0)
        monkeypatch.setattr(build_exe, "run_selftest", lambda *a, **k: res)
        rc = build_exe.main([])
        assert rc == 0

    def test_no_selftest打印警告且返回0(self, monkeypatch, tmp_path, capsys):
        self._prepare(monkeypatch, tmp_path)

        def fail_if_called(*a, **k):
            raise AssertionError("--no-selftest 不应调用 run_selftest")

        monkeypatch.setattr(build_exe, "run_selftest", fail_if_called)
        rc = build_exe.main(["--no-selftest"])
        out = capsys.readouterr().out
        assert rc == 0
        assert "[WARNING] 已跳过自检，产物未通过发布验收门" in out

    def test_无本机硬编码路径且支持sample参数(self, monkeypatch, tmp_path, capsys):
        source = open(os.path.join(ROOT, "scripts", "build_exe.py"),
                      "r", encoding="utf-8").read()
        assert "bigcreation" not in source
        assert "sample_data" not in source
        assert "E:\\" not in source
        assert not hasattr(build_exe, "DEFAULT_DATASET")

        self._prepare(monkeypatch, tmp_path)
        sample = tmp_path / "custom_sample.nc"
        build_exe.create_mini_sample_nc(str(sample))
        assert sample.is_file()
        with nc.Dataset(str(sample)) as ds:
            assert "sst" in ds.variables
            assert "lat" in ds.variables
            assert "lon" in ds.variables

        seen = {}

        def fake_selftest(exe, sample_path=None, timeout=600):
            seen["exe"] = exe
            seen["sample_path"] = sample_path
            return build_exe.SelftestResult(True, n_ok=1)

        monkeypatch.setattr(build_exe, "run_selftest", fake_selftest)
        rc = build_exe.main(["--sample", str(sample)])
        assert rc == 0
        assert seen["sample_path"] == str(sample)
        assert seen["exe"].endswith("NCSight.exe")
        capsys.readouterr()


# ==========================================================================
# release.py
# ==========================================================================
def _git(repo, *args):
    r = subprocess.run(["git"] + list(args), cwd=str(repo),
                       capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    assert r.returncode == 0, "git %s 失败：%s %s" % (" ".join(args), r.stdout, r.stderr)
    return (r.stdout or "").strip()


def _write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    with open(str(path), "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def _make_repo(tmp_path, stage="stable"):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init")
    _git(repo, "config", "user.name", "NCSight Tester")
    _git(repo, "config", "user.email", "tester@example.com")
    _git(repo, "config", "commit.gpgsign", "false")
    _git(repo, "config", "tag.gpgsign", "false")
    _git(repo, "config", "core.autocrlf", "false")

    classifier = release.STAGE_CLASSIFIERS[stage]
    _write(repo / "ncsight" / "version.py",
           "__version__ = \"0.1.0\"\n\n__stage__ = \"%s\"\n\n"
           "__release_date__ = \"2026-01-01\"\n" % stage)
    _write(repo / "CHANGELOG.md",
           "# 更新日志\n\n## [Unreleased]\n\n### 计划中\n- （待补充）\n\n---\n\n"
           "## [0.1.0] - 2026-01-01\n\n### 新增\n- 初始版本\n")
    _write(repo / "pyproject.toml",
           "[project]\nname = \"ncsight\"\nclassifiers = [\n"
           "    \"%s\",\n]\n" % classifier)
    _write(repo / "README.md", "# demo\n")
    _git(repo, "add", "ncsight/version.py", "CHANGELOG.md", "pyproject.toml", "README.md")
    _git(repo, "commit", "-m", "chore: initial release scaffold")
    _git(repo, "tag", "-a", "v0.1.0", "-m", "NCSight v0.1.0")
    return repo


class TestReleaseCheck:
    def test_HEAD等于tag且未发布占位时check通过(self, tmp_path, capsys):
        repo = _make_repo(tmp_path)
        assert release.collect_release_problems(root=str(repo)) == []
        rc = release.main(["check"], root=str(repo))
        out = capsys.readouterr().out
        assert rc == 0
        assert "通过" in out

    def test_检出tag后未登记到Unreleased的提交漂移(self, tmp_path, capsys):
        repo = _make_repo(tmp_path)
        _write(repo / "feature.py", "print('new feature')\n")
        _git(repo, "add", "feature.py")
        _git(repo, "commit", "-m", "feat: 未登记的新功能")

        problems = release.collect_release_problems(root=str(repo))
        assert any("未发布" in p and "Unreleased" in p for p in problems), problems
        rc = release.main(["check"], root=str(repo))
        out = capsys.readouterr().out
        assert rc == 1
        assert "Unreleased" in out
        assert "v0.1.0" in out

        # 在 [Unreleased] 登记实质条目并提交后，漂移应消除
        changelog = repo / "CHANGELOG.md"
        text = changelog.read_text(encoding="utf-8")
        text = text.replace("- （待补充）", "- 新增：补全发布门禁校验")
        changelog.write_text(text, encoding="utf-8", newline="\n")
        _git(repo, "add", "CHANGELOG.md")
        _git(repo, "commit", "-m", "docs: 登记未发布变更")
        assert release.collect_release_problems(root=str(repo)) == []
        assert release.main(["check"], root=str(repo)) == 0
        capsys.readouterr()

    def test_未发布条目解析忽略占位与空段(self):
        empty = "## [Unreleased]\n\n### 计划中\n- （待补充）\n\n---\n\n## [0.1.0]\n"
        assert release.extract_unreleased_entries(empty) == []
        assert release.has_substantive_unreleased(empty) is False
        assert release.has_substantive_unreleased(
            "## [Unreleased]\n\n---\n\n## [0.1.0]\n") is False
        assert release.has_substantive_unreleased(
            "## [Unreleased]\n\n### 修复\n- 修复发布门禁假通过\n") is True

    def test_检出pyproject分类器与stage不一致(self, tmp_path, capsys):
        repo = _make_repo(tmp_path)
        _write(repo / "pyproject.toml",
               "[project]\nname = \"ncsight\"\nclassifiers = [\n"
               "    \"Development Status :: 3 - Alpha\",\n]\n")
        _write(repo / "CHANGELOG.md",
               "# 更新日志\n\n## [Unreleased]\n\n### 修复\n- 对齐阶段分类器\n\n---\n\n"
               "## [0.1.0] - 2026-01-01\n\n### 新增\n- 初始版本\n")
        _git(repo, "add", "pyproject.toml", "CHANGELOG.md")
        _git(repo, "commit", "-m", "docs: 模拟阶段不一致")

        problems = release.check_classifier_consistency(root=str(repo))
        assert problems
        joined = " ".join(problems)
        assert "Development Status" in joined
        assert "stable" in joined
        assert "Production/Stable" in joined

        rc = release.main(["check"], root=str(repo))
        out = capsys.readouterr().out
        assert rc == 1
        assert "Development Status" in out

    def test_dev阶段的分类器映射自洽(self, tmp_path):
        repo = _make_repo(tmp_path, stage="dev")
        assert release.check_classifier_consistency(root=str(repo)) == []


class TestReleaseBump:
    def test_bump_commit仅暂存受控发布文件不卷入无关改动(self, tmp_path):
        repo = _make_repo(tmp_path)
        _write(repo / "notes_untracked.txt", "不要提交我\n")
        _write(repo / "README.md", "# modified locally\n")

        rc = release.main(
            ["bump", "patch", "--commit", "--allow-dirty"], root=str(repo))
        assert rc == 0

        committed = _git(repo, "show", "--name-only", "--pretty=format:", "HEAD")
        files = sorted(x.strip() for x in committed.splitlines() if x.strip())
        assert files == ["CHANGELOG.md", "ncsight/version.py"]
        assert "notes_untracked.txt" not in committed

        # 无关未跟踪文件仍在工作区，且未被提交
        status = _git(repo, "status", "--porcelain")
        assert "notes_untracked.txt" in status
        assert "README.md" in status
        assert _git(repo, "tag", "--list", "v0.1.1") == "v0.1.1"
        assert "__version__ = \"0.1.1\"" in (
            repo / "ncsight" / "version.py").read_text(encoding="utf-8")
        assert "## [0.1.1]" in (repo / "CHANGELOG.md").read_text(encoding="utf-8")

    def test_脚本中不存在整仓暂存命令(self):
        source = open(os.path.join(ROOT, "scripts", "release.py"),
                      "r", encoding="utf-8").read()
        assert "git add -A" not in source
        assert '"add", "-A"' not in source
        assert "'add', '-A'" not in source


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
