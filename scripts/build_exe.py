"""Build a standalone zero-console Windows executable (`PyInstaller` or `Nuitka`) for Vayu."""

from __future__ import annotations

import argparse
import importlib.util
import shutil
import subprocess
import sys
from pathlib import Path

HIDDEN_IMPORTS: tuple[str, ...] = (
    "vayu",
    "vayu.paths",
    "PySide6",
    "PySide6.QtCore",
    "PySide6.QtGui",
    "PySide6.QtWidgets",
    "PySide6.QtNetwork",
    "faster_whisper",
    "piper",
    "sounddevice",
    "mss",
    "sqlite3",
    "pydantic_settings",
)

COLLECT_DATA_PACKAGES: tuple[str, ...] = (
    "piper",
    "faster_whisper",
    "openwakeword",
    "sounddevice",
)

COLLECT_BINARY_PACKAGES: tuple[str, ...] = ("onnxruntime",)

ICON_SIZES: tuple[tuple[int, int], ...] = (
    (16, 16),
    (32, 32),
    (48, 48),
    (64, 64),
    (256, 256),
)


def generate_vayu_icon(output_path: Path) -> Path:
    """Render a multi-resolution `.ico` (obsidian circle + cyan Vayu orb) via Pillow."""
    from PIL import Image, ImageDraw

    output_path.parent.mkdir(parents=True, exist_ok=True)
    size = 256
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    # Dark obsidian slate circular canvas (#0B0F19) with subtle slate border (#1E293B)
    margin = 10
    draw.ellipse(
        (margin, margin, size - margin, size - margin),
        fill=(11, 15, 25, 255),
        outline=(30, 41, 59, 255),
        width=8,
    )

    # Soft cyan halo (#38BDF8) + concentric ring + crisp glowing core
    center = size // 2
    halo_r = 86
    draw.ellipse(
        (center - halo_r, center - halo_r, center + halo_r, center + halo_r),
        fill=(56, 189, 248, 48),
    )
    ring_r = 66
    draw.ellipse(
        (center - ring_r, center - ring_r, center + ring_r, center + ring_r),
        outline=(56, 189, 248, 255),
        width=12,
    )
    core_r = 28
    draw.ellipse(
        (center - core_r, center - core_r, center + core_r, center + core_r),
        fill=(56, 189, 248, 255),
    )

    img.save(output_path, format="ICO", sizes=list(ICON_SIZES))
    return output_path


def render_version_info_resource(
    *,
    name: str,
    description: str,
    company: str,
    version: str = "0.1.0.0",
) -> str:
    """Generate a PyInstaller Windows `VSVersionInfo` metadata resource string."""
    parts = [int(p) for p in (version.split(".") + ["0", "0", "0", "0"])[:4]]
    ver_tuple = f"({parts[0]}, {parts[1]}, {parts[2]}, {parts[3]})"
    exe_filename = f"{name}.exe"
    return (
        "# UTF-8\n"
        "VSVersionInfo(\n"
        "  ffi=FixedFileInfo(\n"
        f"    filevers={ver_tuple},\n"
        f"    prodvers={ver_tuple},\n"
        "    mask=0x3f,\n"
        "    flags=0x0,\n"
        "    OS=0x40004,\n"
        "    fileType=0x1,\n"
        "    subtype=0x0,\n"
        "    date=(0, 0)\n"
        "  ),\n"
        "  kids=[\n"
        "    StringFileInfo([\n"
        "      StringTable(\n"
        "        '040904B0',\n"
        "        [\n"
        f"          StringStruct('CompanyName', {company!r}),\n"
        f"          StringStruct('FileDescription', {description!r}),\n"
        f"          StringStruct('FileVersion', {version!r}),\n"
        f"          StringStruct('InternalName', {name!r}),\n"
        f"          StringStruct('OriginalFilename', {exe_filename!r}),\n"
        f"          StringStruct('ProductName', {name!r}),\n"
        f"          StringStruct('ProductVersion', {version!r}),\n"
        "        ]\n"
        "      )\n"
        "    ]),\n"
        "    VarFileInfo([VarStruct('Translation', [1033, 1200])])\n"
        "  ]\n"
        ")\n"
    )


def build_pyinstaller_command(
    *,
    entrypoint: Path,
    name: str,
    version_file: Path,
    dist_dir: Path,
    work_dir: Path,
    icon_file: Path | None = None,
    onefile: bool = False,
    python_exe: str = sys.executable,
) -> list[str]:
    """Construct `PyInstaller` CLI invocation for a zero-console Windows executable."""
    cmd = [
        python_exe,
        "-m",
        "PyInstaller",
        "--noconfirm",
        "--clean",
        "--noconsole",
        "--onefile" if onefile else "--onedir",
        "--name",
        name,
        "--distpath",
        str(dist_dir),
        "--workpath",
        str(work_dir),
        "--specpath",
        str(work_dir),
        "--version-file",
        str(version_file),
    ]
    if icon_file is not None:
        cmd.extend(["--icon", str(icon_file)])
    for pkg in COLLECT_DATA_PACKAGES:
        cmd.extend(["--collect-data", pkg])
    for pkg in COLLECT_BINARY_PACKAGES:
        cmd.extend(["--collect-binaries", pkg])
    for mod in HIDDEN_IMPORTS:
        cmd.extend(["--hidden-import", mod])
    cmd.append(str(entrypoint))
    return cmd


def build_nuitka_command(
    *,
    entrypoint: Path,
    name: str,
    description: str,
    company: str,
    dist_dir: Path,
    work_dir: Path,
    icon_file: Path | None = None,
    onefile: bool = False,
    python_exe: str = sys.executable,
) -> list[str]:
    """Construct `Nuitka` CLI invocation compiling Python bytecode natively to C/C++."""
    cmd = [
        python_exe,
        "-m",
        "nuitka",
        "--standalone",
        "--assume-yes-for-downloads",
        "--windows-console-mode=disable",
        "--enable-plugin=pyside6",
        f"--output-filename={name}.exe",
        f"--output-dir={dist_dir}",
        f"--windows-company-name={company}",
        f"--windows-product-name={name}",
        f"--windows-file-description={description}",
        "--windows-file-version=0.1.0.0",
        "--windows-product-version=0.1.0.0",
        "--include-package=vayu",
    ]
    if icon_file is not None:
        cmd.append(f"--windows-icon-from-ico={icon_file}")
    if onefile:
        cmd.append("--onefile")
    for pkg in COLLECT_DATA_PACKAGES:
        cmd.append(f"--include-package-data={pkg}")
    for mod in HIDDEN_IMPORTS:
        if mod != "vayu":
            cmd.append(f"--include-module={mod}")
    _ = work_dir
    cmd.append(str(entrypoint))
    return cmd


def _copy_runtime_env_example(repo_root: Path, target_dir: Path) -> Path | None:
    src = repo_root / ".env.example"
    dest = target_dir / ".env"
    if src.is_file() and not dest.exists():
        target_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dest)
        return dest
    return None


def _parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        prog="build_exe",
        description="Build standalone zero-console Windows executable for Vayu HUD.",
    )
    parser.add_argument(
        "--name",
        default="DesktopHost",
        help='Output binary & product name (default: "DesktopHost").',
    )
    parser.add_argument(
        "--description",
        default="Windows Desktop Utility Service",
        help='Windows FileDescription metadata (default: "Windows Desktop Utility Service").',
    )
    parser.add_argument(
        "--company",
        default="Local Workstation",
        help='Windows CompanyName metadata (default: "Local Workstation").',
    )
    parser.add_argument(
        "--compiler",
        choices=("pyinstaller", "nuitka"),
        default="pyinstaller",
        help="Packager backend (default: pyinstaller; nuitka compiles C/C++).",
    )
    parser.add_argument(
        "--onefile",
        action="store_true",
        help="Bundle into a single .exe (slower cold start; default is --onedir).",
    )
    parser.add_argument(
        "--output-dir",
        default="dist",
        help="Destination folder for compiled binary (default: dist).",
    )
    parser.add_argument(
        "--build-dir",
        default="build",
        help="Temporary build & version-resource folder (default: build).",
    )
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    repo_root = Path(__file__).resolve().parent.parent
    entrypoint = repo_root / "src" / "vayu" / "__main__.py"
    build_dir = (repo_root / args.build_dir).resolve()
    dist_dir = (repo_root / args.output_dir).resolve()
    build_dir.mkdir(parents=True, exist_ok=True)
    dist_dir.mkdir(parents=True, exist_ok=True)

    module_name = "PyInstaller" if args.compiler == "pyinstaller" else "nuitka"
    if importlib.util.find_spec(module_name) is None:
        pkg_hint = "pyinstaller" if args.compiler == "pyinstaller" else "nuitka ordered-set zstandard"
        print(
            f"[build_exe] {module_name} is not installed in {sys.executable}.\n"
            f"Install it cleanly inside .venv when ready to build:\n"
            f"    .\\.venv\\Scripts\\pip.exe install {pkg_hint}"
        )
        return 1

    icon_file = generate_vayu_icon(build_dir / "vayu.ico")
    version_file = build_dir / f"{args.name}_version_info.txt"
    version_file.write_text(
        render_version_info_resource(
            name=args.name,
            description=args.description,
            company=args.company,
        ),
        encoding="utf-8",
    )

    if args.compiler == "pyinstaller":
        cmd = build_pyinstaller_command(
            entrypoint=entrypoint,
            name=args.name,
            version_file=version_file,
            dist_dir=dist_dir,
            work_dir=build_dir / f"{args.name}_work",
            icon_file=icon_file,
            onefile=args.onefile,
        )
    else:
        cmd = build_nuitka_command(
            entrypoint=entrypoint,
            name=args.name,
            description=args.description,
            company=args.company,
            dist_dir=dist_dir,
            work_dir=build_dir / f"{args.name}_work",
            icon_file=icon_file,
            onefile=args.onefile,
        )

    print("[build_exe] Running:", " ".join(cmd))
    completed = subprocess.run(cmd, cwd=str(repo_root), check=False)
    if completed.returncode == 0:
        bundle_root = dist_dir if args.onefile else (dist_dir / args.name)
        copied_env = _copy_runtime_env_example(repo_root, bundle_root)
        exe_path = bundle_root / f"{args.name}.exe"
        print("\n[build_exe] Build complete:")
        print(f"  Executable : {exe_path}")
        if copied_env is not None:
            print(f"  Config     : {copied_env} (copied from .env.example)")
        print("  Next steps :")
        print(f"    1. Ensure Ollama is installed (Vayu auto-starts `ollama serve` on boot if needed).")
        print(f"    2. Optional: copy `models/` into `{bundle_root}` for offline Piper/Whisper voice.")
        print(f"    3. Launch `{exe_path}` (Ctrl+Alt+V show/hide, Ctrl+Alt+Space Push-to-Talk, F11 fullscreen).")
    return int(completed.returncode)


if __name__ == "__main__":
    sys.exit(main())
