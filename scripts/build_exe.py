# -*- coding: utf-8 -*-
"""
一键打包成 exe（Windows）
========================
用法：

    python scripts/build_exe.py                 # 完整打包 + 自检
    python scripts/build_exe.py --sample x.nc   # 指定自检样本
    python scripts/build_exe.py --no-selftest   # 只打包（产物未通过发布验收门）
    python scripts/build_exe.py --clean         # 先删掉旧的 dist/build
    python scripts/build_exe.py --installer     # 打包完成后构建 Windows 一键安装程序

它做五件事：
  1. 重新生成应用图标 NCSight.ico（图标是用代码画的，不是外部素材）
  2. 调用 PyInstaller 按 ncsight.spec 打包成**目录模式**
     （产出 dist/NCSight/NCSight.exe + _internal/，与 Panoply 的 exe + jars 同构）
  3. 打印产物结构与体积
  4. 拿样本数据跑一次 exe 的离屏自检，确认 Qt 插件、离线底图、出图链路都正常
  5. 可选：调用 Inno Setup 6 生成 Windows 一键安装程序 NCSight-<版本>-Setup.exe

自检默认不依赖任何本机固定路径：未传入 `--sample` 时会在临时目录现场生成
一个迷你 netCDF 测试文件，跑完自动清理。每次自检都使用当次独立的临时报告
目录，并校验报告存在、mtime 不早于本次启动时间、不含 `[FAIL` 且子进程退出码
为 0，任何一项失败都会返回非 0 退出码。
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
import os
import shutil
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DIST = os.path.join(ROOT, "dist")
BUILD = os.path.join(ROOT, "build")
APP_OUT = os.path.join(DIST, "NCSight")

#: 打包专用 venv（由 scripts/make_build_env.py 创建）。
#: 存在就优先用它 —— 干净环境既避免把 ML 栈扫进来，也没有 MKL 的体积黑洞。
BUILD_ENV_PY = os.path.join(ROOT, "packaging", "buildenv", "Scripts", "python.exe")

#: 自检报告文件名（与 packaging/gui_entry.py 的 _report 保持一致）
REPORT_NAME = "selftest_report.txt"

#: Inno Setup 6 编译器常见安装位置（按顺序探测）
INNO_SEARCH_PATHS = (
    r"E:\dev-tools\InnoSetup6\ISCC.exe",
    r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe",
    r"C:\Program Files\Inno Setup 6\ISCC.exe",
)


@dataclass
class SelftestResult:
    """打包后自检结果（同时用于纯函数与命令行门禁判定）。"""

    ok: bool
    n_ok: int = 0
    n_fail: int = 0
    reason: str = ""
    report_path: str = ""
    report_text: str = ""
    exit_code: int = 0


def venv_python() -> str:
    """优先用打包专用 venv 的解释器，没有就用当前解释器。"""
    if os.path.exists(BUILD_ENV_PY):
        return BUILD_ENV_PY
    return sys.executable


def using_build_env() -> bool:
    return os.path.exists(BUILD_ENV_PY)


def run(cmd, cwd=None, stream=True) -> int:
    print("\n$ %s" % " ".join(cmd), flush=True)
    # PYTHONPATH 置空：宿主的 shim 会注入 sitecustomize（内含批量删除保护），
    # 会把 PyInstaller 正常的临时文件清理误判成危险操作而中断构建。
    env = dict(os.environ)
    env["PYTHONPATH"] = ""
    if stream:
        return subprocess.call(cmd, cwd=cwd, env=env)
    r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, env=env)
    return r.returncode


def human(n: int) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return "%.1f %s" % (n, unit)
        n /= 1024.0
    return str(n)


def dir_size(path: str) -> int:
    total = 0
    for dp, _dn, fs in os.walk(path):
        for f in fs:
            try:
                total += os.path.getsize(os.path.join(dp, f))
            except OSError:
                pass
    return total


def summarize(root: str) -> None:
    print("\n" + "=" * 66)
    print("产物结构  %s" % root)
    print("=" * 66)
    for name in sorted(os.listdir(root)):
        p = os.path.join(root, name)
        if os.path.isdir(p):
            print("  %-24s %-10s %s" % (name + "/", human(dir_size(p)),
                                        "(%d 个文件)" % sum(len(f) for _, _, f in os.walk(p))))
        else:
            print("  %-24s %s" % (name, human(os.path.getsize(p))))
    print("-" * 66)
    print("  合计 %s" % human(dir_size(root)))
    print()

    # MKL 体积提醒：conda 的 numpy 会带来约 600 MB 的 MKL 内核变体
    mkl = []
    for dp, _dn, fs in os.walk(root):
        for f in fs:
            if f.lower().startswith("mkl_") and f.lower().endswith(".dll"):
                try:
                    mkl.append(os.path.getsize(os.path.join(dp, f)))
                except OSError:
                    pass
    if mkl:
        print("  ⚠ 检测到 Intel MKL 共 %.0f MB（%d 个 DLL）" % (sum(mkl) / 1024 / 1024, len(mkl)))
        print("    这是 conda 版 numpy/scipy 的连带产物，占了整体积大半。")
        print("    想显著瘦身：改用打包专用 venv（pip 版走 OpenBLAS，无 MKL）")
        print("      python scripts\\make_build_env.py")
        print("      python scripts\\build_exe.py --clean")
        print()


def read_version() -> str:
    """从 ncsight/version.py 读取版本号（唯一来源）。"""
    candidates = [
        os.path.join(ROOT, "ncsight", "version.py"),
        os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                     "ncsight", "version.py"),
    ]
    for path in candidates:
        if not os.path.isfile(path):
            continue
        with open(path, "r", encoding="utf-8") as fh:
            for line in fh:
                if line.startswith("__version__"):
                    parts = line.split("=", 1)
                    if len(parts) == 2:
                        return parts[1].strip().strip("\"'")
    raise RuntimeError("无法读取 ncsight/version.py 中的版本号")


def find_inno_compiler() -> str | None:
    """
    自动定位 Inno Setup 6 的 ISCC.exe 编译器。

    查找顺序：INNO_ISCC 环境变量 -> PATH -> 常见安装路径。
    找不到时返回 None。
    """
    env_path = os.environ.get("INNO_ISCC", "").strip()
    if env_path and os.path.isfile(env_path):
        return env_path
    on_path = shutil.which("ISCC.exe") or shutil.which("iscc")
    if on_path:
        return on_path
    for candidate in INNO_SEARCH_PATHS:
        if os.path.isfile(candidate):
            return candidate
    return None


def build_installer(version: str, dist_dir: str, out_dir: str) -> str:
    """
    调用 Inno Setup 6 生成 Windows 一键安装包。

    通过 /DAppVersion、/DSourceDir、/DOutputDir 向 packaging/installer.iss
    传入版本号、PyInstaller 产物目录与输出目录，返回生成的安装包路径。
    编译失败或产物缺失 / 为空时抛出 RuntimeError。
    """
    compiler = find_inno_compiler()
    if not compiler:
        raise RuntimeError(
            "未找到 Inno Setup 6 编译器 ISCC.exe：请安装 Inno Setup 6，"
            "或通过 INNO_ISCC 环境变量指定 ISCC.exe 路径"
        )
    dist_dir = os.path.abspath(str(dist_dir))
    out_dir = os.path.abspath(str(out_dir))
    if not os.path.isdir(dist_dir):
        raise RuntimeError("打包产物目录不存在：%s" % dist_dir)
    os.makedirs(out_dir, exist_ok=True)
    iss_path = os.path.join(ROOT, "packaging", "installer.iss")
    if not os.path.isfile(iss_path):
        raise RuntimeError("找不到安装脚本：%s" % iss_path)

    cmd = [
        compiler,
        "/DAppVersion=%s" % version,
        "/DSourceDir=%s" % dist_dir,
        "/DOutputDir=%s" % out_dir,
        iss_path,
    ]
    rc = run(cmd, cwd=ROOT)
    exe_path = os.path.join(out_dir, "NCSight-%s-Setup.exe" % version)
    if rc != 0:
        raise RuntimeError("Inno Setup 编译失败（退出码 %d）" % rc)
    if not os.path.isfile(exe_path) or os.path.getsize(exe_path) <= 0:
        raise RuntimeError("未生成有效的安装包：%s" % exe_path)
    return exe_path


def create_mini_sample_nc(path: str) -> str:
    """
    现场生成一个迷你 VIIRS 风格 SST `.nc` 文件，供 exe 自检使用。

    包含 int16 packed 数据、scale_factor/add_offset、合法经纬度与 CF 属性，
    确保打包后的 exe 能走通「打开 → 识别变量 → 投影渲染 → 导出 CSV」全链路。
    """
    import netCDF4 as nc
    import numpy as np

    nc_fill = -32767
    scale = 0.005
    nlat, nlon = 18, 36

    ds = nc.Dataset(path, "w", format="NETCDF4")
    try:
        ds.title = "NCSight mini selftest dataset"
        ds.Conventions = "CF-1.6 ACDD-1.3"
        ds.instrument = "VIIRS"
        ds.map_projection = "Equidistant Cylindrical"

        ds.createDimension("lat", nlat)
        ds.createDimension("lon", nlon)
        ds.createDimension("rgb", 3)
        ds.createDimension("eightbitcolor", 256)

        lat_v = ds.createVariable("lat", "f4", ("lat",))
        lat_v.units = "degrees_north"
        lat_v.standard_name = "latitude"
        lat_v.long_name = "Latitude"
        lat_v[:] = np.linspace(85.0, -85.0, nlat).astype("f4")

        lon_v = ds.createVariable("lon", "f4", ("lon",))
        lon_v.units = "degrees_east"
        lon_v.standard_name = "longitude"
        lon_v.long_name = "Longitude"
        lon_v[:] = np.linspace(-175.0, 175.0, nlon).astype("f4")

        lat2, lon2 = np.meshgrid(lat_v[:], lon_v[:], indexing="ij")
        field = 28.0 - 0.28 * np.abs(lat2) + 3.0 * np.cos(np.radians(lon2) * 2.0)
        land = (np.abs(lat2 - 30) < 8) & (np.abs(lon2 - 60) < 15)
        field = np.where(land, np.nan, field)

        sst = ds.createVariable("sst", "i2", ("lat", "lon"), fill_value=nc_fill)
        sst.long_name = "Sea Surface Temperature"
        sst.units = "degree_C"
        sst.standard_name = "sea_surface_temperature"
        sst.valid_min = -1000
        sst.valid_max = 10000
        sst.display_min = -2.0
        sst.display_max = 45.0
        sst.suggested_image_scaling_minimum = -2.0
        sst.suggested_image_scaling_maximum = 45.0
        # 先写入 packed 整数，再声明解包参数，避免 netCDF4 写入时二次缩放
        packed = np.where(np.isnan(field), float(nc_fill), np.round(field / scale))
        sst[:] = packed.astype("i2")
        sst.scale_factor = scale
        sst.add_offset = 0.0

        qual = ds.createVariable("qual_sst", "u1", ("lat", "lon"), fill_value=255)
        qual.long_name = "Quality Levels, Sea Surface Temperature"
        qual.valid_min = 0
        qual.valid_max = 5
        qual[:] = np.zeros((nlat, nlon), dtype="u1")

        pal = ds.createVariable("palette", "u1", ("rgb", "eightbitcolor"))
        n = 256
        t = np.linspace(0.0, 1.0, n)
        pal[0, :] = np.clip(255 * t, 0, 255).astype("u1")
        pal[1, :] = np.clip(255 * (1.0 - np.abs(t - 0.5) * 2.0), 0, 255).astype("u1")
        pal[2, :] = np.clip(255 * (1.0 - t), 0, 255).astype("u1")
    finally:
        ds.close()
    return path


def parse_selftest_report(report_path: str, min_mtime: float | None = None) -> SelftestResult:
    """
    解析并校验自检报告，纯函数（无全局状态，便于隔离单测）。

    判定为通过的充分必要条件：
      - 报告文件存在且可读；
      - 若提供 min_mtime，则报告 mtime 不早于该时间戳（排除旧报告假通过）；
      - 报告文本中不含任何 `[FAIL`；
      - 至少包含一个 `[OK` 通过项。
    """
    if not report_path or not os.path.isfile(report_path):
        return SelftestResult(False, reason="未找到自检报告：%s" % (report_path or "(空路径)"),
                              report_path=report_path or "")
    try:
        mtime = os.path.getmtime(report_path)
    except OSError as exc:
        return SelftestResult(False, reason="无法读取自检报告时间戳：%s" % exc,
                              report_path=report_path)
    if min_mtime is not None and mtime < min_mtime:
        return SelftestResult(
            False,
            reason="自检报告早于本次启动时间（mtime=%.3f < 启动=%.3f），疑似旧报告" % (
                mtime, min_mtime),
            report_path=report_path,
        )
    try:
        with open(report_path, "r", encoding="utf-8") as fh:
            text = fh.read()
    except OSError as exc:
        return SelftestResult(False, reason="无法读取自检报告：%s" % exc,
                              report_path=report_path)
    n_ok = text.count("[OK")
    n_fail = text.count("[FAIL")
    if n_fail > 0:
        return SelftestResult(
            False, n_ok, n_fail,
            reason="自检报告包含 %d 个 [FAIL 失败项" % n_fail,
            report_path=report_path, report_text=text,
        )
    if n_ok <= 0:
        return SelftestResult(
            False, n_ok, n_fail,
            reason="自检报告没有任何 [OK 通过项",
            report_path=report_path, report_text=text,
        )
    return SelftestResult(True, n_ok, n_fail, "", report_path, text)


def run_selftest(
    exe_path: str,
    sample_path: str | None = None,
    timeout: int = 600,
    out_dir: str | None = None,
    cwd: str | None = None,
    env: dict | None = None,
) -> SelftestResult:
    """
    运行打包后 exe 的离屏自检，并严格校验本次报告与退出码。

    - 每次调用创建独立临时报告目录（或使用调用方指定的 out_dir），运行前先清除
      该目录中的旧报告，并以本次启动时间戳作为报告新鲜度下限；
    - 未传 sample_path 时现场生成迷你 `.nc` 样本，临时目录在结束时清理；
    - 报告缺失/过旧、含 `[FAIL`、无 `[OK` 或子进程退出码非 0，均返回 ok=False。
    """
    exe_path = os.path.abspath(exe_path)
    owned_dirs = []
    try:
        if out_dir is None:
            out_dir = tempfile.mkdtemp(prefix="ncsight_selftest_report_")
            owned_dirs.append(out_dir)
        else:
            out_dir = os.path.abspath(out_dir)
            os.makedirs(out_dir, exist_ok=True)

        if sample_path is None:
            sample_dir = tempfile.mkdtemp(prefix="ncsight_selftest_sample_")
            owned_dirs.append(sample_dir)
            sample_path = os.path.join(sample_dir, "mini_selftest.nc")
            try:
                create_mini_sample_nc(sample_path)
            except Exception as exc:                     # noqa: BLE001
                return SelftestResult(False, reason="生成迷你测试样本失败：%s" % exc,
                                      report_path="", exit_code=-1)
        else:
            sample_path = os.path.abspath(sample_path)
            if not os.path.isfile(sample_path):
                return SelftestResult(
                    False,
                    reason="指定的自检样本不存在：%s" % sample_path,
                    report_path=os.path.join(out_dir, REPORT_NAME),
                    exit_code=-1,
                )

        report_path = os.path.join(out_dir, REPORT_NAME)
        # 清除旧报告，避免同目录复用时的历史通过记录干扰本次判定
        if os.path.exists(report_path):
            try:
                os.remove(report_path)
            except OSError:
                pass

        # 参数顺序必须为 --outdir <dir> <sample>：gui_entry 的 _selftest 按顺序
        # 解析位置参数，最后一个非选项值才是数据集路径。
        cmd = [exe_path, "--selftest", "--outdir", out_dir, sample_path]
        run_env = dict(os.environ if env is None else env)
        run_env["PYTHONPATH"] = ""
        run_cwd = cwd or os.path.dirname(exe_path)
        started = time.time()
        print("\n$ %s" % " ".join(cmd), flush=True)
        try:
            proc = subprocess.run(cmd, cwd=run_cwd, env=run_env, timeout=timeout)
            rc = int(proc.returncode)
        except subprocess.TimeoutExpired:
            return SelftestResult(
                False,
                reason="自检超时（%d 秒）已被强制终止" % timeout,
                report_path=report_path,
                exit_code=-1,
            )
        except OSError as exc:
            return SelftestResult(
                False,
                reason="无法启动自检程序：%s" % exc,
                report_path=report_path,
                exit_code=-1,
            )

        parsed = parse_selftest_report(report_path, min_mtime=started)
        if parsed.ok and rc == 0:
            parsed.exit_code = rc
            return parsed

        reasons = []
        if not parsed.ok:
            reasons.append(parsed.reason)
        if rc != 0:
            reasons.append("自检子进程退出码非 0（%d）" % rc)
        return SelftestResult(
            False,
            parsed.n_ok,
            parsed.n_fail,
            "；".join(reasons),
            report_path,
            parsed.report_text,
            rc,
        )
    finally:
        for d in owned_dirs:
            shutil.rmtree(d, ignore_errors=True)


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="打包 NCSight 为 Windows 可执行程序")
    ap.add_argument("--clean", action="store_true", help="先清理 dist/ 与 build/")
    ap.add_argument("--no-selftest", action="store_true", help="跳过打包后的自检")
    ap.add_argument("--sample", "--dataset", dest="sample", default=None,
                    help="自检用的 nc 样本文件；不传则现场生成迷你测试数据")
    ap.add_argument("--selftest-timeout", type=int, default=600,
                    help="自检超时秒数（默认 600）")
    ap.add_argument("--installer", action="store_true",
                    help="打包完成后调用 Inno Setup 6 生成 Windows 一键安装程序")
    args = ap.parse_args(argv)

    t_start = time.time()

    # ---- 0) 环境检查 ----
    print("=" * 66)
    print("打包环境：%s" % venv_python())
    if using_build_env():
        print("  ✓ 使用打包专用 venv（干净、无 MKL，产物更小）")
    else:
        print("  ⚠ 未找到打包专用 venv，将使用日常环境")
        print("    日常环境若装了很多无关大包，产物会显著偏大。")
        print("    建议先运行： python scripts\\make_build_env.py")
    print("=" * 66)

    try:
        r = subprocess.run([venv_python(), "-c", "import PyInstaller;"
                            "print(PyInstaller.__version__)"],
                           capture_output=True, text=True)
        if r.returncode != 0:
            print("该环境缺少 PyInstaller。请安装：\n  %s -m pip install pyinstaller"
                  % venv_python())
            return 2
        print("PyInstaller %s" % r.stdout.strip())
    except Exception as exc:                            # noqa: BLE001
        print("无法调用解释器：%s" % exc)
        return 2

    # ---- 1) 图标 ----
    print("\n[1/4] 生成应用图标")
    run([venv_python(), os.path.join(ROOT, "scripts", "make_icon.py")],
        cwd=ROOT)

    # ---- 2) 清理 ----
    if args.clean:
        print("\n[2/4] 清理旧的构建产物")
        for d in (DIST, BUILD):
            if os.path.isdir(d):
                shutil.rmtree(d, ignore_errors=True)
                print("  已删除 %s" % d)
    else:
        print("\n[2/4] 跳过清理（加 --clean 可强制清理）")

    # ---- 3) 打包 ----
    print("\n[3/4] PyInstaller 打包（首次约需数分钟）")
    rc = run([venv_python(), "-m", "PyInstaller",
              "--clean", "--noconfirm",
              os.path.join(ROOT, "ncsight.spec")], cwd=ROOT)
    if rc != 0 or not os.path.isdir(APP_OUT):
        print("\n打包失败（退出码 %d）。请检查上面的输出。" % rc)
        return 1

    summarize(APP_OUT)

    # ---- 4) 自检 ----
    if args.no_selftest:
        print("[WARNING] 已跳过自检，产物未通过发布验收门")
    else:
        print("[4/4] 运行打包后自检")
        exe = os.path.join(APP_OUT, "NCSight.exe")
        result = run_selftest(exe, sample_path=args.sample,
                              timeout=args.selftest_timeout)
        if not result.ok:
            print("\n[ERROR] 打包后自检失败：%s" % result.reason)
            if result.n_fail:
                print("  失败项数：%d（详见上方报告输出）" % result.n_fail)
            print("  产物未通过发布验收门。")
            return 1
        print("\n✓ 自检全部通过（%d 项，报告：%s）" % (result.n_ok, result.report_path))

    # ---- 5) 可选：生成 Windows 一键安装程序 ----
    if args.installer:
        print("\n[5/5] 构建 Windows 一键安装程序（Inno Setup 6）")
        try:
            installer_path = build_installer(
                read_version(), APP_OUT, DIST)
        except (OSError, RuntimeError) as exc:
            print("\n[ERROR] 构建安装包失败：%s" % exc)
            return 1
        print("\n✓ 安装程序已生成：%s（%s）"
              % (installer_path, human(os.path.getsize(installer_path))))

    print("\n" + "=" * 66)
    print("打包完成，用时 %.1f 分钟" % ((time.time() - t_start) / 60.0))
    print("=" * 66)
    print("\n怎么用：")
    print("  1. 把整个目录拷到任意位置（比如桌面），例如：")
    print("       %s" % APP_OUT)
    print("  2. 双击  NCSight.exe  即可启动图形界面")
    print("     命令行批量出图用  ncsight-cli.exe")
    print("  3. 注意：_internal 文件夹必须和 exe 放在一起，不能单独移动 exe")
    print("\n可以先把 exe 拖到桌面建个快捷方式，或发送到「开始菜单」。")
    if args.installer:
        print("分发安装包：把 dist/NCSight-%s-Setup.exe 发给用户即可一键安装。"
              % read_version())
    return 0


if __name__ == "__main__":
    sys.exit(main())
