# -*- coding: utf-8 -*-
"""发布门禁与打包自检的回归测试（全部隔离在临时目录，不触碰真实 git 历史）。"""

from __future__ import annotations

import importlib.util
import os
import re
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
        assert "private_dataset" not in source
        assert not re.search(r"[A-Za-z]:\\\\[^\"'\n]*\.nc\b", source)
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

    def test_installer参数调用构建安装包并返回0(self, monkeypatch, tmp_path, capsys):
        self._prepare(monkeypatch, tmp_path)
        monkeypatch.setattr(build_exe, "read_version", lambda: "0.7.5")
        monkeypatch.setattr(build_exe, "run_selftest", lambda *a, **k: build_exe.SelftestResult(True, n_ok=1))
        called = {}

        def fake_build(version, dist_dir, out_dir):
            called["version"] = version
            called["dist_dir"] = dist_dir
            called["out_dir"] = out_dir
            os.makedirs(out_dir, exist_ok=True)
            path = os.path.join(out_dir, "NCSight-%s-Setup.exe" % version)
            with open(path, "wb") as fh:
                fh.write(b"setup")
            return path

        monkeypatch.setattr(build_exe, "build_installer", fake_build)
        rc = build_exe.main(["--installer"])
        out = capsys.readouterr().out
        assert rc == 0
        assert called["version"] == "0.7.5"
        assert called["out_dir"] == str(tmp_path / "dist")
        assert "安装程序已生成" in out

    def test_installer构建失败返回非0(self, monkeypatch, tmp_path, capsys):
        self._prepare(monkeypatch, tmp_path)
        monkeypatch.setattr(build_exe, "read_version", lambda: "0.7.5")
        monkeypatch.setattr(build_exe, "run_selftest", lambda *a, **k: build_exe.SelftestResult(True, n_ok=1))

        def fail_build(version, dist_dir, out_dir):
            raise RuntimeError("未找到 Inno Setup 6 编译器")

        monkeypatch.setattr(build_exe, "build_installer", fail_build)
        rc = build_exe.main(["--installer"])
        out = capsys.readouterr().out
        assert rc == 1
        assert "构建安装包失败" in out


class TestInnoInstaller:
    def test_优先使用INNO_ISCC环境变量(self, monkeypatch, tmp_path):
        fake = tmp_path / "ISCC.exe"
        fake.write_text("fake", encoding="utf-8")
        monkeypatch.setenv("INNO_ISCC", str(fake))
        monkeypatch.setattr(build_exe.shutil, "which", lambda *_: None)
        assert build_exe.find_inno_compiler() == str(fake)

    def test_从PATH查找ISCC(self, monkeypatch, tmp_path):
        monkeypatch.delenv("INNO_ISCC", raising=False)
        fake = tmp_path / "ISCC.exe"

        def fake_which(name):
            return str(fake) if name.lower() == "iscc.exe" else None

        monkeypatch.setattr(build_exe.shutil, "which", fake_which)
        assert build_exe.find_inno_compiler() == str(fake)

    def test_按常见路径顺序搜索ISCC(self, monkeypatch, tmp_path):
        monkeypatch.delenv("INNO_ISCC", raising=False)
        monkeypatch.setattr(build_exe.shutil, "which", lambda *_: None)
        fake = tmp_path / "InnoSetup6" / "ISCC.exe"
        fake.parent.mkdir()
        fake.write_text("fake", encoding="utf-8")
        monkeypatch.setattr(build_exe, "INNO_SEARCH_PATHS",
                            (str(tmp_path / "missing.exe"), str(fake)))
        assert build_exe.find_inno_compiler() == str(fake)

    def test_找不到ISCC返回None(self, monkeypatch):
        monkeypatch.delenv("INNO_ISCC", raising=False)
        monkeypatch.setattr(build_exe.shutil, "which", lambda *_: None)
        monkeypatch.setattr(build_exe, "INNO_SEARCH_PATHS", ())
        assert build_exe.find_inno_compiler() is None

    def test_build_installer传递定义参数并校验产物(self, monkeypatch, tmp_path):
        dist_dir = tmp_path / "dist" / "NCSight"
        dist_dir.mkdir(parents=True)
        out_dir = tmp_path / "dist"
        compiler = tmp_path / "ISCC.exe"
        compiler.write_text("fake", encoding="utf-8")
        monkeypatch.setattr(build_exe, "find_inno_compiler", lambda: str(compiler))
        seen = {}

        def fake_run(cmd, cwd=None, **kwargs):
            seen["cmd"] = list(cmd)
            seen["cwd"] = cwd
            setup = out_dir / "NCSight-9.9.9-Setup.exe"
            setup.write_bytes(b"setup-binary")
            return 0

        monkeypatch.setattr(build_exe, "run", fake_run)
        got = build_exe.build_installer("9.9.9", str(dist_dir), str(out_dir))
        assert got == str(out_dir / "NCSight-9.9.9-Setup.exe")
        cmd = seen["cmd"]
        assert cmd[0] == str(compiler)
        assert "/DAppVersion=9.9.9" in cmd
        assert ("/DSourceDir=%s" % dist_dir) in cmd
        assert ("/DOutputDir=%s" % out_dir) in cmd
        assert cmd[-1].endswith(os.path.join("packaging", "installer.iss"))
        assert seen["cwd"] == build_exe.ROOT

    def test_build_installer缺少编译器报错(self, monkeypatch):
        monkeypatch.setattr(build_exe, "find_inno_compiler", lambda: None)
        with pytest.raises(RuntimeError, match="Inno Setup"):
            build_exe.build_installer("0.7.5", "dist/NCSight", "dist")

    def test_build_installer编译失败报错(self, monkeypatch, tmp_path):
        dist_dir = tmp_path / "dist" / "NCSight"
        dist_dir.mkdir(parents=True)
        compiler = tmp_path / "ISCC.exe"
        compiler.write_text("fake", encoding="utf-8")
        monkeypatch.setattr(build_exe, "find_inno_compiler", lambda: str(compiler))
        monkeypatch.setattr(build_exe, "run", lambda *a, **k: 2)
        with pytest.raises(RuntimeError, match="编译失败"):
            build_exe.build_installer("0.7.5", str(dist_dir), str(tmp_path / "dist"))

    def test_build_installer产物缺失或为空报错(self, monkeypatch, tmp_path):
        dist_dir = tmp_path / "dist" / "NCSight"
        dist_dir.mkdir(parents=True)
        out_dir = tmp_path / "dist"
        compiler = tmp_path / "ISCC.exe"
        compiler.write_text("fake", encoding="utf-8")
        monkeypatch.setattr(build_exe, "find_inno_compiler", lambda: str(compiler))
        monkeypatch.setattr(build_exe, "run", lambda *a, **k: 0)
        with pytest.raises(RuntimeError, match="未生成有效"):
            build_exe.build_installer("0.7.5", str(dist_dir), str(out_dir))

        setup = out_dir / "NCSight-0.7.5-Setup.exe"
        setup.write_bytes(b"")
        with pytest.raises(RuntimeError, match="未生成有效"):
            build_exe.build_installer("0.7.5", str(dist_dir), str(out_dir))

    def test_installer_iss语法结构完整(self):
        iss_path = os.path.join(ROOT, "packaging", "installer.iss")
        with open(iss_path, "r", encoding="utf-8-sig") as fh:
            text = fh.read()
        required = [
            "OutputBaseFilename=NCSight-{#AppVersion}-Setup",
            "PrivilegesRequired=lowest",
            "PrivilegesRequiredOverridesAllowed=dialog",
            "SetupIconFile=..\\NCSight.ico",
            "UninstallDisplayIcon={app}\\NCSight.exe",
            "LicenseFile=..\\LICENSE",
            "Compression=lzma2/normal",
            "SolidCompression=yes",
            "Source: \"{#SourceDir}\\*\"",
            "recursesubdirs",
            "THIRD_PARTY.md",
            "README.md",
            "Default.isl",
            "ChineseSimplified.isl",
            "desktopicon",
            "checkedonce",
            "addtopath",
            "HKCU",
            "Environment",
            "{group}\\NCSight 海视",
            "{autodesktop}\\NCSight 海视",
            "立即运行 NCSight 海视",
            "NeedsAddPath",
        ]
        for item in required:
            assert item in text, "installer.iss 缺少：%s" % item
        # 默认目录直接使用 {autopf}，普通用户模式下由 Inno 自动映射到用户程序目录
        assert "DefaultDirName={autopf}\\NCSight" in text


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


def _load_gui_entry():
    """按文件路径加载打包入口，避免依赖 packaging 是包。"""
    path = os.path.join(ROOT, "packaging", "gui_entry.py")
    mod_name = "_ncsight_test_gui_entry"
    if mod_name in sys.modules:
        return sys.modules[mod_name]
    spec = importlib.util.spec_from_file_location(mod_name, path)
    mod = importlib.util.module_from_spec(spec)
    sys.modules[mod_name] = mod
    spec.loader.exec_module(mod)
    return mod


class TestGuiEntryNoConsole:
    def test_无控制台时fail和参数解析不崩溃(self, monkeypatch):
        gui_entry = _load_gui_entry()
        import ctypes

        # 避免 Windows 上真的弹出模态消息框阻塞测试
        monkeypatch.setattr(
            ctypes, "windll",
            SimpleNamespace(user32=SimpleNamespace(MessageBoxW=lambda *a: 0)),
            raising=False,
        )
        with monkeypatch.context() as m:
            m.setattr(sys, "stdout", None)
            m.setattr(sys, "stderr", None)
            gui_entry._fail("测试无控制台错误")
            gui_entry._safe_print("应静默跳过", flush=True)
            gui_entry._safe_flush()
            out_dir, dataset = gui_entry._parse_selftest_args(
                ["--outdir", r"C:\tmp\out"])
        assert out_dir == r"C:\tmp\out"
        assert dataset is None

    def test_outdir路径不会被误当作dataset(self):
        gui_entry = _load_gui_entry()
        out_dir, dataset = gui_entry._parse_selftest_args(
            ["--outdir", "/data/out"])
        assert out_dir == "/data/out"
        assert dataset is None

        out_dir, dataset = gui_entry._parse_selftest_args(
            ["--outdir", "/data/out", "/data/a.nc"])
        assert out_dir == "/data/out"
        assert dataset == "/data/a.nc"

        out_dir, dataset = gui_entry._parse_selftest_args(
            ["/data/a.nc", "--outdir", "/data/out"])
        assert out_dir == "/data/out"
        assert dataset == "/data/a.nc"


if __name__ == "__main__":
    sys.exit(pytest.main([__file__, "-q"]))
