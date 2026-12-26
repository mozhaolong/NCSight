# -*- coding: utf-8 -*-
"""
版本发布辅助脚本
================
用法：

    python scripts/release.py show                     # 显示当前版本
    python scripts/release.py bump patch               # 0.3.0 -> 0.3.1
    python scripts/release.py bump minor               # 0.3.0 -> 0.4.0
    python scripts/release.py bump minor --commit      # 同时提交并打 tag
    python scripts/release.py bump 1.0.0 --commit      # 指定确切版本号
    python scripts/release.py check                    # 一致性自检

它做四件事（顺序固定，失败即停）：
  1. 改 ncsight/version.py 的 __version__ 与 __release_date__（版本号唯一来源）
  2. 把 CHANGELOG.md 的 [Unreleased] 段落落到新版本号下
  3. 可选：仅显式暂存受控发布文件后 git commit + tag vX.Y.Z
  4. 打印下一步该做什么

**为什么要有这个脚本**：手工改版本号最容易出的错是「代码里是 0.4.0、
CHANGELOG 里是 0.3.1、git tag 还是旧的」。三处不同步之后，
排查线上问题是灾难。脚本把三处绑在一起，从流程上消灭这个问题。
"""

from __future__ import annotations

import argparse
import datetime as dt
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VERSION_PY = os.path.join(ROOT, "ncsight", "version.py")
CHANGELOG = os.path.join(ROOT, "CHANGELOG.md")
PYPROJECT = os.path.join(ROOT, "pyproject.toml")

#: bump --commit 时允许暂存的受控发布文件（严禁整仓暂存）
RELEASE_FILES = ("ncsight/version.py", "CHANGELOG.md")

#: version.py 的 __stage__ 与 PyPI Development Status 分类器的自洽映射
STAGE_CLASSIFIERS = {
    "dev": "Development Status :: 2 - Pre-Alpha",
    "alpha": "Development Status :: 3 - Alpha",
    "beta": "Development Status :: 4 - Beta",
    "rc": "Development Status :: 4 - Beta",
    "stable": "Development Status :: 5 - Production/Stable",
}

_PLACEHOLDER_RE = re.compile(
    r"^(?:[（(]\s*)?(?:待补充|暂无|无|tbd|todo|本次没有留下记录.*)\s*(?:[）)])?$",
    re.IGNORECASE,
)


def _paths(root=None):
    """返回 (version.py, CHANGELOG.md, pyproject.toml) 路径，支持传入临时仓库根目录。"""
    base = ROOT if root is None else os.path.abspath(str(root))
    return (
        os.path.join(base, "ncsight", "version.py"),
        os.path.join(base, "CHANGELOG.md"),
        os.path.join(base, "pyproject.toml"),
    )


# --------------------------------------------------------------------------
def parse_version_info(version_path=None, root=None) -> dict:
    """解析 version.py 中的 __version__ / __stage__ / __release_date__。"""
    path = version_path or _paths(root)[0]
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()

    def _pick(name: str) -> str:
        m = re.search(r'^%s\s*=\s*["\']([^"\']+)["\']' % name, text, re.M)
        if not m:
            raise ValueError("在 %s 里找不到 %s" % (path, name))
        return m.group(1)

    return {
        "version": _pick("__version__"),
        "stage": _pick("__stage__"),
        "release_date": _pick("__release_date__"),
    }


def _read_version(root=None) -> str:
    try:
        return parse_version_info(root=root)["version"]
    except (OSError, ValueError) as exc:
        raise SystemExit("读取版本失败：%s" % exc)


def _parse(v: str):
    m = re.match(r"^(\d+)\.(\d+)\.(\d+)", v)
    if not m:
        raise SystemExit("版本号格式不正确：%s（应为 MAJOR.MINOR.PATCH）" % v)
    return tuple(int(x) for x in m.groups())


def _bump(current: str, part: str) -> str:
    if re.match(r"^\d+\.\d+\.\d+", part):
        return part
    major, minor, patch = _parse(current)
    if part == "major":
        return "%d.0.0" % (major + 1)
    if part == "minor":
        return "%d.%d.0" % (major, minor + 1)
    if part == "patch":
        return "%d.%d.%d" % (major, minor, patch + 1)
    raise SystemExit("未知的版本段：%s（可选 major/minor/patch 或确切版本号）" % part)


def _write_version(new: str, stage: str, root=None) -> None:
    path = _paths(root)[0]
    today = dt.date.today().isoformat()
    with open(path, "r", encoding="utf-8") as fh:
        text = fh.read()
    text = re.sub(r'^__version__\s*=\s*["\'][^"\']+["\']',
                  '__version__ = "%s"' % new, text, count=1, flags=re.M)
    text = re.sub(r'^__stage__\s*=\s*["\'][^"\']+["\']',
                  '__stage__ = "%s"' % stage, text, count=1, flags=re.M)
    text = re.sub(r'^__release_date__\s*=\s*["\'][^"\']+["\']',
                  '__release_date__ = "%s"' % today, text, count=1, flags=re.M)
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def _roll_changelog(new: str, root=None) -> bool:
    """
    把 [Unreleased] 的内容落到「## [new] - 日期」下，并重建一个空的 [Unreleased]。

    CHANGELOG 结构（节选）：
        ## [Unreleased]
        ### 计划中 ...
        ---
        ## [0.3.0] - 2026-09-23
        ...
    """
    changelog_path = _paths(root)[1]
    if not os.path.exists(changelog_path):
        print("  ! 找不到 CHANGELOG.md，跳过")
        return False
    with open(changelog_path, "r", encoding="utf-8") as fh:
        text = fh.read()

    marker = "## [Unreleased]"
    start = text.find(marker)
    if start < 0:
        print("  ! CHANGELOG.md 里没有 [Unreleased] 段落，跳过")
        return False

    after = text[start + len(marker):]
    nxt = re.search(r"^## \[", after, re.M)
    if nxt:
        body = after[:nxt.start()]
        tail = after[nxt.start():]
    else:
        body = after
        tail = ""

    body_clean = body.strip()
    # 去掉尾部多余的分隔线
    body_clean = re.sub(r"\n-{3,}\s*$", "", body_clean).strip()
    if not body_clean:
        body_clean = "### 变更\n- （本次没有留下记录，请补充）"

    today = dt.date.today().isoformat()
    new_block = (
        "## [Unreleased]\n\n"
        "### 计划中\n- （待补充）\n\n"
        "---\n\n"
        "## [%s] - %s\n\n%s\n\n"
        "---\n\n" % (new, today, body_clean)
    )
    out = text[:start] + new_block + tail
    # 同步底部链接
    out = re.sub(r"^\[Unreleased\]: .*$",
                 "[Unreleased]: https://github.com/mozhaolong/NCSight/compare/v%s...HEAD" % new,
                 out, count=1, flags=re.M)
    with open(changelog_path, "w", encoding="utf-8") as fh:
        fh.write(out)
    return True


def _git(*args, root=None) -> int:
    base = ROOT if root is None else os.path.abspath(str(root))
    return subprocess.call(["git"] + list(args), cwd=base)


def _git_output(args, root=None):
    """执行 git 查询命令，返回 (returncode, stdout, stderr)。"""
    base = ROOT if root is None else os.path.abspath(str(root))
    r = subprocess.run(["git"] + list(args), cwd=base,
                       capture_output=True, text=True,
                       encoding="utf-8", errors="replace")
    return r.returncode, (r.stdout or "").strip(), (r.stderr or "").strip()


def _has_git(root=None) -> bool:
    try:
        rc, _out, _err = _git_output(["rev-parse", "--is-inside-work-tree"], root=root)
        return rc == 0
    except Exception:                                   # noqa: BLE001
        return False


def _working_tree_clean(root=None) -> bool:
    rc, out, _err = _git_output(["status", "--porcelain"], root=root)
    return rc == 0 and not out


def extract_unreleased_section(text: str):
    """提取 CHANGELOG 中 `## [Unreleased]` 到下一个 `## [` 之间的正文。"""
    m = re.search(r"^## \[Unreleased\][^\n]*\n", text, re.M)
    if not m:
        return None
    rest = text[m.end():]
    nxt = re.search(r"^## \[", rest, re.M)
    return rest[:nxt.start()] if nxt else rest


def extract_unreleased_entries(text: str) -> list:
    """提取 `[Unreleased]` 下的实质变更条目（忽略标题、分隔线、占位句与注释）。"""
    section = extract_unreleased_section(text)
    if section is None:
        return []
    entries = []
    in_comment = False
    for raw in section.splitlines():
        line = raw.strip()
        if not line:
            continue
        if in_comment:
            if "-->" in line:
                in_comment = False
            continue
        if line.startswith("<!--"):
            if "-->" not in line:
                in_comment = True
            continue
        if line.startswith("#"):
            continue
        if re.match(r"^[-*_]{3,}$", line):
            continue
        cleaned = re.sub(r"^[-*+]\s+", "", line)
        cleaned = re.sub(r"^\d+[.)]\s+", "", cleaned).strip()
        if not cleaned or _PLACEHOLDER_RE.match(cleaned):
            continue
        entries.append(cleaned)
    return entries


def has_substantive_unreleased(text: str) -> bool:
    """判断 CHANGELOG 的 [Unreleased] 段落是否已有实质变更记录。"""
    return bool(extract_unreleased_entries(text))


def latest_release_tag(root=None):
    """返回当前 HEAD 最近可达的 v* 发布 tag，没有则返回 None。"""
    rc, out, _err = _git_output(
        ["describe", "--tags", "--abbrev=0", "--match", "v*"], root=root)
    if rc == 0 and out:
        return out.splitlines()[0].strip()
    rc, out, _err = _git_output(
        ["tag", "--list", "v*", "--sort=-v:refname"], root=root)
    if rc == 0 and out:
        return out.splitlines()[0].strip()
    return None


def unreleased_commits(root=None) -> list:
    """返回最新发布 tag 之后尚未发布的提交（短哈希列表）。"""
    tag = latest_release_tag(root)
    if not tag:
        return []
    rc, out, _err = _git_output(["rev-list", "%s..HEAD" % tag], root=root)
    if rc != 0 or not out:
        return []
    return [line.strip() for line in out.splitlines() if line.strip()]


def unreleased_drift_problems(root=None, changelog_path=None) -> list:
    """
    检查「最新 tag 之后有未发布提交，但 [Unreleased] 为空/仅占位」的漂移。
    """
    problems = []
    tag = latest_release_tag(root)
    commits = unreleased_commits(root)
    if not tag or not commits:
        return problems
    path = changelog_path or _paths(root)[1]
    if not os.path.exists(path):
        problems.append(
            "最新 tag %s 之后有 %d 个尚未发布的提交，但缺少 CHANGELOG.md，"
            "无法确认变更已登记到 [Unreleased]" % (tag, len(commits)))
        return problems
    try:
        with open(path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except OSError as exc:
        problems.append("无法读取 CHANGELOG.md：%s" % exc)
        return problems
    if not has_substantive_unreleased(text):
        problems.append(
            "最新 tag %s 之后有 %d 个尚未发布的提交（如 %s），但 CHANGELOG.md 的 "
            "## [Unreleased] 段落为空或仅有占位内容，请补充实质变更条目"
            % (tag, len(commits), commits[0][:7]))
    return problems


def check_classifier_consistency(root=None, version_path=None, pyproject_path=None) -> list:
    """
    校验 pyproject.toml 的 Development Status classifier 与 version.py 的
    __stage__ 是否逻辑自洽，返回问题列表（空列表表示一致）。
    """
    problems = []
    vpath = version_path or _paths(root)[0]
    ppath = pyproject_path or _paths(root)[2]
    try:
        info = parse_version_info(version_path=vpath)
    except (OSError, ValueError) as exc:
        return ["读取版本信息失败，无法校验阶段分类器：%s" % exc]
    stage = info["stage"]
    expected = STAGE_CLASSIFIERS.get(stage)
    if expected is None:
        return ["ncsight/version.py 的 __stage__ = \"%s\" 不是受支持阶段（可选：%s）"
                % (stage, ", ".join(sorted(STAGE_CLASSIFIERS)))]
    if not os.path.exists(ppath):
        return ["缺少 pyproject.toml，无法校验 Development Status 分类器"]
    try:
        with open(ppath, "r", encoding="utf-8") as fh:
            pyproject_text = fh.read()
    except OSError as exc:
        return ["无法读取 pyproject.toml：%s" % exc]
    m = re.search(r"[\"']\s*(Development Status\s*::\s*[^\"']+?)\s*[\"']", pyproject_text)
    if not m:
        return ["pyproject.toml 缺少 Development Status classifier"
                "（应与 __stage__ = \"%s\" 对应「%s」）" % (stage, expected)]
    actual = " ".join(m.group(1).split()).strip()
    if actual != expected:
        problems.append(
            "pyproject.toml 的 classifier 为「%s」，与 ncsight/version.py 的 "
            "__stage__ = \"%s\" 不一致（应为「%s」）" % (actual, stage, expected))
    return problems


def collect_release_problems(root=None) -> list:
    """汇总发布一致性自检的全部问题（支持传入临时仓库根目录做隔离测试）。"""
    vpath, cpath, ppath = _paths(root)
    problems = []
    version = None
    try:
        info = parse_version_info(version_path=vpath)
        version = info["version"]
    except (OSError, ValueError) as exc:
        problems.append("无法读取版本信息：%s" % exc)

    if os.path.exists(cpath):
        try:
            with open(cpath, "r", encoding="utf-8") as fh:
                text = fh.read()
            if version and "## [%s]" % version not in text:
                problems.append("CHANGELOG.md 里没有 ## [%s] 段落" % version)
            if "## [Unreleased]" not in text:
                problems.append("CHANGELOG.md 缺少 [Unreleased] 段落")
        except OSError as exc:
            problems.append("无法读取 CHANGELOG.md：%s" % exc)
    else:
        problems.append("缺少 CHANGELOG.md")

    if version is not None:
        problems.extend(check_classifier_consistency(
            root=root, version_path=vpath, pyproject_path=ppath))

    if _has_git(root):
        if version:
            rc, out, _err = _git_output(["tag", "--list", "v%s" % version], root=root)
            if not out.split():
                problems.append("还没有为 v%s 打 git tag（发布时用 --commit）" % version)
        if not _working_tree_clean(root):
            problems.append("工作区有未提交的改动")
        problems.extend(unreleased_drift_problems(root=root, changelog_path=cpath))

    return problems


def stage_release_files(root=None) -> int:
    """仅显式暂存受控发布文件，绝不整仓暂存无关改动。"""
    base = ROOT if root is None else os.path.abspath(str(root))
    existing = [rel for rel in RELEASE_FILES if os.path.exists(os.path.join(base, rel))]
    if not existing:
        return 1
    return _git("add", "--", *existing, root=root)


# --------------------------------------------------------------------------
def cmd_show(args) -> int:
    root = getattr(args, "_root", None)
    v = _read_version(root=root)
    print("当前版本：v%s" % v)
    if _has_git(root):
        rc, out, _err = _git_output(["tag", "--list", "v*"], root=root)
        tags = [t for t in (out or "").split() if t] if rc == 0 else []
        print("已有 git tag：%s" % (", ".join(tags[-8:]) or "（无）"))
    return 0


def cmd_check(args) -> int:
    root = getattr(args, "_root", None)
    v = _read_version(root=root)
    problems = collect_release_problems(root=root)

    print("版本一致性自检：v%s" % v)
    if not problems:
        print("  ✓ 通过")
        return 0
    for p in problems:
        print("  ✗ %s" % p)
    return 1


def cmd_bump(args) -> int:
    root = getattr(args, "_root", None)
    old = _read_version(root=root)
    new = _bump(old, args.part)
    stage = "stable" if args.stable else "dev"

    if _has_git(root) and not _working_tree_clean(root) and args.commit:
        print("工作区有未提交的改动，请先提交或加上 --allow-dirty。")
        if not args.allow_dirty:
            return 1

    print("发布：v%s -> v%s（阶段 %s）" % (old, new, stage))
    _write_version(new, stage, root=root)
    print("  ✓ 已更新 ncsight/version.py")
    if _roll_changelog(new, root=root):
        print("  ✓ 已滚动 CHANGELOG.md")

    if args.commit:
        if not _has_git(root):
            print("  ! 这不是一个 git 仓库，跳过提交")
        else:
            # 只暂存受控发布文件，工作区里的其他修改/未跟踪文件绝不能被卷入提交
            if stage_release_files(root=root) != 0:
                print("  ✗ 暂存受控发布文件失败")
                return 1
            rc = _git("commit", "-m", "release: v%s" % new, "--", *RELEASE_FILES, root=root)
            if rc != 0:
                print("  ✗ git 提交失败（退出码 %d）" % rc)
                return 1
            rc = _git("tag", "-a", "v%s" % new, "-m", "NCSight v%s" % new, root=root)
            if rc != 0:
                print("  ✗ git tag 失败（退出码 %d）" % rc)
                return 1
            print("  ✓ 已提交并打 tag v%s" % new)

    print("\n下一步：")
    print("  1. 复核 CHANGELOG.md 的措辞")
    print("  2. 跑测试： python -m pytest")
    if args.commit:
        print("  3. 推送：  git push && git push --tags")
    else:
        print("  3. 提交：  git add ncsight/version.py CHANGELOG.md && "
              "git commit -m 'release: v%s'" % new)
        print("     打标签：git tag -a v%s -m 'NCSight v%s'" % (new, new))
    return 0


def main(argv=None, root=None) -> int:
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:                           # noqa: BLE001
                pass
    p = argparse.ArgumentParser(description="NCSight 版本发布辅助")
    sub = p.add_subparsers(dest="cmd")

    s = sub.add_parser("show", help="显示当前版本与已有 tag")
    s.set_defaults(func=cmd_show)

    s = sub.add_parser("check", help="版本号、CHANGELOG 与 git tag 的一致性自检")
    s.set_defaults(func=cmd_check)

    s = sub.add_parser("bump", help="提升版本号")
    s.add_argument("part", help="major / minor / patch，或确切版本号如 1.0.0")
    s.add_argument("--commit", action="store_true", help="同时 git 提交并打 tag")
    s.add_argument("--stable", action="store_true",
                   help="标记为稳定版（__stage__ = stable）")
    s.add_argument("--allow-dirty", action="store_true",
                   help="允许在脏工作区上打 tag")
    s.set_defaults(func=cmd_bump)

    args = p.parse_args(argv)
    if not getattr(args, "cmd", None):
        p.print_help()
        return 0
    if root is not None:
        args._root = root
    return int(args.func(args) or 0)


if __name__ == "__main__":
    sys.exit(main())
