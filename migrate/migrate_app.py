"""Run the DOPPIO migration from a copied VID tree.

Preflight is the default. Pass --apply to rewrite paths and lay out the voice
folder. Pass --install-envs to create the Python environments. This program
does not change drivers, the NVIDIA Control Panel, or monitor cables.
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

import migrate_lib


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Prepare VID on DOPPIO for the Italian voice clone.")
    parser.add_argument("--vid-root", default="", help="Copied VID folder. Defaults to the folder that contains src.")
    parser.add_argument("--voice-root", default="", help="Voice data folder. On DOPPIO the default is D:\\voice.")
    parser.add_argument("--old-root", default=migrate_lib.OLD_ROOT_DEFAULT, help="Path prefix still written in the copied configs.")
    parser.add_argument("--apply", action="store_true", help="Rewrite configs and create the voice folder.")
    parser.add_argument("--install-envs", action="store_true", help="Create the VID, Qwen, and VoxCPM2 environments.")
    parser.add_argument("--download-models", action="store_true", help="Also download the VoxCPM2 weights.")
    parser.add_argument("--dry-run", action="store_true", help="Show the apply actions without writing them.")
    parser.add_argument("--force-venv", action="store_true", help="Recreate an environment even when it already runs.")
    return parser


def _run(command: migrate_lib.Command) -> int:
    print(f"\n> {command.title}", flush=True)
    print(subprocess.list2cmdline(command.argv), flush=True)
    completed = subprocess.run(list(command.argv), cwd=command.cwd)
    return int(completed.returncode)


def main(argv: list[str] | None = None) -> int:
    args = _build_parser().parse_args(argv)
    if args.install_envs or args.download_models:
        args.apply = True
    vid_root = Path(args.vid_root) if args.vid_root else migrate_lib.default_vid_root()
    computer = os.environ.get("COMPUTERNAME", "")
    voice_root = migrate_lib.default_voice_root(computer, args.voice_root or None)
    gpus, gpu_error = migrate_lib.query_gpus()
    interpreters = migrate_lib.query_interpreters()

    lines = ["VID migration"]
    lines.extend(migrate_lib.preflight_lines(vid_root, voice_root, computer, gpus, interpreters, gpu_error))
    exit_code = 0
    missing, _optional = migrate_lib.tree_gaps(vid_root)
    if missing:
        exit_code = 2

    if args.apply or args.dry_run:
        result = migrate_lib.apply_migration(
            vid_root,
            voice_root,
            args.old_root,
            dry_run=args.dry_run,
            install_envs=args.install_envs,
            download_models=args.download_models,
            force_venv=args.force_venv,
            gpus=gpus,
            interpreters=interpreters,
            computer_name=computer,
        )
        lines.append("")
        lines.append("Apply" if not args.dry_run else "Dry run")
        lines.extend(result.lines)
        if result.commands:
            lines.append("Commands:")
            lines.extend(f"  {command.title}: {subprocess.list2cmdline(command.argv)}" for command in result.commands)
        if args.install_envs and not args.dry_run and computer.upper() != migrate_lib.SOURCE_COMPUTER:
            for command in result.commands:
                code = _run(command)
                if code != 0:
                    lines.append(f"Stopped because this command failed ({code}): {command.title}")
                    exit_code = code or 1
                    break
    else:
        lines.append("")
        lines.append("No files were changed. On DOPPIO, run this again with --apply.")
        lines.append("Add --install-envs to create the Python environments, and --download-models to fetch VoxCPM2.")

    report = "\n".join(lines).rstrip() + "\n"
    report_path = migrate_lib.package_dir() / "last_report.txt"
    try:
        report_path.write_text(report, encoding="utf-8", newline="\n")
    except OSError as exc:
        print(f"Could not write {report_path}: {exc}", file=sys.stderr)
    print(report, end="")
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
