"""在独立工作目录构建 Windows 单文件版澄台。"""
import shutil
import subprocess
import sys
import tempfile
import venv
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"


def build_frontend(work: Path, npm: str) -> Path:
    # 只复制构建输入，避免 npm ci 清空开发环境或打包历史产物。
    source = ROOT / "frontend"
    target = work / "frontend"
    shutil.copytree(source / "src", target / "src")
    for name in ("package.json", "package-lock.json", "index.html", "vite.config.ts", "tsconfig.json"):
        shutil.copy2(source / name, target / name)
    subprocess.run([npm, "ci", "--include=dev", "--no-audit", "--no-fund"], cwd=target, check=True)
    subprocess.run([npm, "run", "build"], cwd=target, check=True)
    return target / "dist"


def build_backend(work: Path, frontend: Path) -> Path:
    source = ROOT / "backend"
    target = work / "backend"
    shutil.copytree(source / "chengtai", target / "chengtai", ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copy2(source / "pyproject.toml", target)

    venv.create(work / "venv", with_pip=True)
    python = work / "venv" / "Scripts" / "python.exe"
    subprocess.run([python, "-m", "pip", "install", "--disable-pip-version-check", "./backend[build]"],
                   cwd=work, check=True)
    # 迁移和清单由 pyproject.toml 的 package-data 声明，渠道实现由注册表动态导入。
    subprocess.run([
        python, "-m", "PyInstaller", "--onefile", "--windowed", "--noupx", "--name", "Chengtai",
        "--icon", ROOT / "scripts" / "Chengtai.ico",
        "--python-option", "X utf8",
        "--collect-data", "chengtai", "--collect-submodules", "chengtai.plugins",
        "--add-data", f"{ROOT / 'LICENSE'}:.",
        "--add-data", f"{frontend}:frontend/dist", target / "chengtai" / "__main__.py",
    ], cwd=work, check=True)
    return work / "dist" / "Chengtai.exe"


def main() -> None:
    if sys.platform != "win32" or sys.version_info < (3, 11):
        raise SystemExit("请在 Windows 上使用 Python 3.11 或更新版本构建。")
    npm = shutil.which("npm.cmd")
    if not npm or not shutil.which("node"):
        raise SystemExit("请安装 Node.js 22.12+ 和 npm，然后重新打开终端。")
    DIST.mkdir(exist_ok=True)
    output = DIST / "Chengtai.exe"
    with tempfile.TemporaryDirectory(prefix="build-", dir=DIST) as directory:
        work = Path(directory)
        frontend = build_frontend(work, npm)
        executable = build_backend(work, frontend)
        try:
            executable.replace(output)
        except PermissionError:
            raise SystemExit(f"无法写入 {output}，请先退出运行中的澄台并检查目录权限。") from None
    print(f"构建完成：{output}")


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as exc:
        sys.exit(exc.returncode)
