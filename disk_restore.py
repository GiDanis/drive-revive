#!/usr/bin/env python3
"""Destructive restore/cleanup tool for external disks on Linux."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass
class Step:
    description: str
    command: list[str] | None = None
    required: bool = True


@dataclass
class RunResult:
    step: Step
    returncode: int | None
    stdout: str
    stderr: str
    skipped: bool = False


def run_command(command: list[str], timeout: int = 120) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        command,
        check=False,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=timeout,
    )


def run_text(command: list[str], timeout: int = 120) -> tuple[int, str]:
    proc = run_command(command, timeout=timeout)
    return proc.returncode, (proc.stdout + proc.stderr).strip()


def require_tool(name: str) -> str:
    path = shutil.which(name)
    if not path:
        raise SystemExit(f"Comando richiesto non trovato: {name}")
    return path


def optional_tool(*names: str) -> str | None:
    for name in names:
        path = shutil.which(name)
        if path:
            return Path(path).name
    return None


def require_block_disk(device: str) -> Path:
    path = Path(device).resolve()
    if not str(path).startswith("/dev/"):
        raise SystemExit(f"Il device deve stare sotto /dev, ricevuto: {device}")
    if not path.exists():
        raise SystemExit(f"Device non trovato: {path}")
    if not stat.S_ISBLK(os.stat(path).st_mode):
        raise SystemExit(f"Il path non sembra un device a blocchi: {path}")
    return path


def lsblk_json(device: Path | None = None) -> dict[str, Any]:
    command = ["lsblk", "--json", "--output", "NAME,PATH,PKNAME,TYPE,SIZE,MODEL,SERIAL,TRAN,HOTPLUG,FSTYPE,MOUNTPOINTS"]
    if device:
        command.append(str(device))
    proc = run_command(command)
    if proc.returncode != 0:
        raise SystemExit(proc.stderr.strip() or "lsblk fallito")
    return json.loads(proc.stdout)


def flatten_nodes(data: dict[str, Any]) -> list[dict[str, Any]]:
    nodes: list[dict[str, Any]] = []

    def visit(node: dict[str, Any]) -> None:
        nodes.append(node)
        for child in node.get("children") or []:
            visit(child)

    for node in data.get("blockdevices", []):
        visit(node)
    return nodes


def mounted_nodes(nodes: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [node for node in nodes if any(node.get("mountpoints") or [])]


def root_is_inside(nodes: list[dict[str, Any]]) -> bool:
    for node in nodes:
        if "/" in (node.get("mountpoints") or []):
            return True
    return False


def partition_path(device: Path, index: int = 1) -> str:
    if device.name.startswith("nvme") or device.name.startswith("mmcblk"):
        return f"{device}p{index}"
    return f"{device}{index}"


def find_first_partition(device: Path) -> str:
    data = lsblk_json(device)
    nodes = flatten_nodes(data)
    for node in nodes:
        if node.get("type") == "part" and node.get("path"):
            return str(node["path"])
    return partition_path(device)


def format_command(filesystem: str, label: str, part: str, check_tools: bool) -> list[str]:
    if filesystem == "ext4":
        if check_tools:
            require_tool("mkfs.ext4")
        return ["mkfs.ext4", "-F", "-L", label, part]
    if filesystem == "exfat":
        tool = optional_tool("mkfs.exfat", "mkexfatfs") if check_tools else "mkfs.exfat"
        if not tool:
            raise SystemExit("Per exFAT installa exfatprogs: sudo apt install exfatprogs")
        return [tool, "-n", label, part]
    if filesystem == "ntfs":
        tool = optional_tool("mkfs.ntfs", "mkntfs") if check_tools else "mkfs.ntfs"
        if not tool:
            raise SystemExit("Per NTFS installa ntfs-3g: sudo apt install ntfs-3g")
        return [tool, "-f", "-F", "-L", label, part]
    if filesystem == "fat32":
        if check_tools:
            require_tool("mkfs.vfat")
        return ["mkfs.vfat", "-F", "32", "-n", label, part]
    raise SystemExit(f"Filesystem non supportato: {filesystem}")


def build_steps(args: argparse.Namespace, device: Path, nodes: list[dict[str, Any]]) -> list[Step]:
    steps: list[Step] = []
    mounted = mounted_nodes(nodes)

    steps.append(Step("Sincronizza cache disco", ["sync"]))

    for node in mounted:
        path = node.get("path") or f"/dev/{node.get('name')}"
        for mountpoint in node.get("mountpoints") or []:
            if mountpoint:
                if args.force_unmount:
                    steps.append(Step(f"Smonta {path} da {mountpoint}", ["umount", mountpoint]))
                else:
                    steps.append(Step(f"Partizione montata: {path} su {mountpoint}; usa --force-unmount", None, required=True))

    if args.discard:
        steps.append(Step("TRIM/discard di tutto il device", ["blkdiscard", "-f", str(device)], required=False))

    steps.extend(
        [
            Step("Rimuove firme filesystem e RAID", ["wipefs", "--all", "--force", str(device)]),
            Step("Azzera primi 32 MiB", ["dd", "if=/dev/zero", f"of={device}", "bs=1M", "count=32", "conv=fsync"]),
        ]
    )

    if optional_tool("sgdisk"):
        steps.append(Step("Cancella GPT/MBR residue con sgdisk", ["sgdisk", "--zap-all", str(device)], required=False))

    if args.clean_only:
        steps.append(Step("Rilegge tabella partizioni", ["partprobe", str(device)], required=False))
        return steps

    steps.extend(
        [
            Step("Crea nuova tabella GPT", ["parted", "-s", str(device), "mklabel", "gpt"]),
            Step("Crea singola partizione primaria", ["parted", "-s", str(device), "mkpart", "primary", "1MiB", "100%"]),
            Step("Rilegge tabella partizioni", ["partprobe", str(device)], required=False),
            Step("Attende udev", ["udevadm", "settle"], required=False),
        ]
    )
    planned_part = partition_path(device)
    steps.append(Step(f"Formatta {planned_part} in {args.filesystem}", format_command(args.filesystem, args.label, planned_part, args.execute)))
    return steps


def validate(args: argparse.Namespace, device: Path, nodes: list[dict[str, Any]]) -> None:
    require_tool("lsblk")
    if args.verify_only:
        return
    require_tool("wipefs")
    require_tool("dd")
    require_tool("parted")
    require_tool("sync")
    optional_tool("partprobe") or require_tool("partprobe")

    root = nodes[0] if nodes else {}
    if root.get("type") != "disk":
        raise SystemExit(f"Usa il disco intero, non una partizione: {device}")
    if root_is_inside(nodes):
        raise SystemExit("Rifiutato: il device contiene la root filesystem.")
    if root.get("tran") != "usb" and not args.allow_non_usb:
        raise SystemExit("Rifiutato: il device non risulta USB. Usa --allow-non-usb solo se sei sicuro.")
    if args.execute:
        if os.geteuid() != 0:
            raise SystemExit("Per --execute serve sudo/root.")
        if not args.i_understand_data_loss:
            raise SystemExit("Manca --i-understand-data-loss.")
        if args.confirm_device != device.name:
            raise SystemExit(f"Conferma errata: usa --confirm-device {device.name}")


def render_plan(device: Path, nodes: list[dict[str, Any]], steps: list[Step], args: argparse.Namespace) -> str:
    root = nodes[0] if nodes else {}
    lines = [
        "Piano ripristino disco",
        f"Device: {device}",
        f"Modello: {root.get('model') or '-'}",
        f"Seriale: {root.get('serial') or '-'}",
        f"Dimensione: {root.get('size') or '-'}",
        f"Trasporto: {root.get('tran') or '-'}",
        f"Modalita: {'ESECUZIONE DISTRUTTIVA' if args.execute else 'DRY-RUN'}",
        "",
        "Step:",
    ]
    for idx, step in enumerate(steps, start=1):
        command = " ".join(step.command) if step.command else "BLOCCO: azione richiesta"
        optional = " opzionale" if not step.required else ""
        lines.append(f"{idx}. {step.description}{optional}: {command}")
    return "\n".join(lines)


def execute_steps(steps: list[Step]) -> list[RunResult]:
    results: list[RunResult] = []
    for step in steps:
        if not step.command:
            results.append(RunResult(step, None, "", "Step senza comando", skipped=True))
            if step.required:
                break
            continue
        if not shutil.which(step.command[0]):
            message = f"Comando non trovato: {step.command[0]}"
            results.append(RunResult(step, None, "", message, skipped=True))
            if step.required:
                break
            continue
        timeout = 24 * 60 * 60 if step.command[0] in {"blkdiscard", "dd"} else 600
        proc = run_command(step.command, timeout=timeout)
        results.append(RunResult(step, proc.returncode, proc.stdout, proc.stderr))
        if proc.returncode != 0 and step.required:
            break
        if step.command[0] in {"parted", "partprobe", "udevadm"}:
            time.sleep(1)
    return results


def print_results(results: list[RunResult]) -> int:
    failed = False
    for idx, result in enumerate(results, start=1):
        status = "SKIP" if result.skipped else ("OK" if result.returncode == 0 else "FAIL")
        print(f"[{status}] {idx}. {result.step.description}")
        if result.stdout.strip():
            print(result.stdout.strip())
        if result.stderr.strip():
            print(result.stderr.strip(), file=sys.stderr)
        if result.returncode not in (0, None) and result.step.required:
            failed = True
    return 1 if failed else 0


def mountpoint_for_partition(partition: str) -> str | None:
    code, output = run_text(["findmnt", "--noheadings", "--output", "TARGET", partition])
    if code == 0 and output:
        return output.splitlines()[0]
    return None


def write_read_test(mountpoint: str, size_mib: int) -> tuple[bool, str]:
    if size_mib <= 0:
        return True, "Test scrittura disabilitato"
    target = Path(mountpoint) / ".ssd_verify_write_test.bin"
    chunk = b"ssd-verify-pattern\0" * 4096
    total_bytes = size_mib * 1024 * 1024
    written = hashlib.sha256()
    read_back = hashlib.sha256()
    try:
        with target.open("wb") as handle:
            remaining = total_bytes
            while remaining > 0:
                data = chunk[: min(len(chunk), remaining)]
                handle.write(data)
                written.update(data)
                remaining -= len(data)
            handle.flush()
            os.fsync(handle.fileno())
        with target.open("rb") as handle:
            for data in iter(lambda: handle.read(1024 * 1024), b""):
                read_back.update(data)
        target.unlink()
        run_command(["sync"])
    except OSError as exc:
        return False, f"Test scrittura/lettura fallito: {exc}"
    if written.hexdigest() != read_back.hexdigest():
        return False, "Test scrittura/lettura fallito: checksum diverso"
    return True, f"Test scrittura/lettura OK ({size_mib} MiB)"


def recent_kernel_storage_errors(since: str) -> list[str]:
    if not shutil.which("journalctl"):
        return []
    code, output = run_text(["journalctl", "-k", "--since", since, "--no-pager"], timeout=30)
    if code != 0:
        return []
    patterns = ("i/o error", "buffer i/o", "reset superspeed", "reset high-speed", "uas_eh", "rejecting i/o", "blk_update_request")
    return [line for line in output.splitlines() if any(pattern in line.lower() for pattern in patterns)]


def verify_device(device: Path, filesystem: str | None, label: str | None, write_test_mib: int, since: str) -> int:
    data = lsblk_json(device)
    nodes = flatten_nodes(data)
    root = nodes[0] if nodes else {}
    partitions = [node for node in nodes if node.get("type") == "part"]
    problems: list[str] = []
    messages: list[str] = []

    messages.append(f"Device: {device} ({root.get('model') or '-'}, {root.get('size') or '-'})")
    if len(partitions) != 1:
        problems.append(f"Numero partizioni inatteso: {len(partitions)}")
    if partitions:
        part = partitions[0]
        part_path = str(part.get("path") or partition_path(device))
        fstype = str(part.get("fstype") or "")
        messages.append(f"Partizione: {part_path}, filesystem: {fstype or '-'}")
        if filesystem and fstype != filesystem:
            problems.append(f"Filesystem atteso {filesystem}, trovato {fstype or '-'}")
        if label:
            code, output = run_text(["lsblk", "-no", "LABEL", part_path])
            actual_label = output.splitlines()[0].strip() if code == 0 and output else ""
            messages.append(f"Label: {actual_label or '-'}")
            if actual_label != label:
                problems.append(f"Label attesa {label}, trovata {actual_label}")
        mountpoint = mountpoint_for_partition(part_path)
        temporary_mount: tempfile.TemporaryDirectory[str] | None = None
        if not mountpoint and os.geteuid() == 0:
            temporary_mount = tempfile.TemporaryDirectory(prefix="ssd-verify-")
            code, output = run_text(["mount", part_path, temporary_mount.name])
            if code == 0:
                mountpoint = temporary_mount.name
            else:
                problems.append(f"Mount temporaneo fallito: {output}")
        if mountpoint:
            messages.append(f"Mountpoint: {mountpoint}")
            ok, message = write_read_test(mountpoint, write_test_mib)
            messages.append(message)
            if not ok:
                problems.append(message)
        else:
            problems.append("Partizione non montata e mount temporaneo non disponibile")
        if temporary_mount:
            run_command(["umount", temporary_mount.name])
            temporary_mount.cleanup()

    kernel_errors = recent_kernel_storage_errors(since)
    if kernel_errors:
        problems.append(f"Log kernel recenti contengono {len(kernel_errors)} errori storage/USB")
        messages.extend(kernel_errors[-20:])
    else:
        messages.append(f"Nessun errore storage/USB recente nei log kernel da: {since}")

    for message in messages:
        print(message)
    if problems:
        print("\nProblemi rilevati:", file=sys.stderr)
        for problem in problems:
            print(f"- {problem}", file=sys.stderr)
        return 1
    print("\nVerifica OK")
    return 0


def list_devices() -> int:
    proc = run_command(["lsblk", "-o", "NAME,PATH,MODEL,SERIAL,SIZE,TRAN,TYPE,FSTYPE,MOUNTPOINTS"])
    print(proc.stdout or proc.stderr)
    return 0 if proc.returncode == 0 else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Ripristino distruttivo e pulizia completa di un disco esterno.")
    parser.add_argument("device", nargs="?", help="Disco intero da ripristinare, es. /dev/sdc")
    parser.add_argument("--list", action="store_true", help="Mostra i dischi disponibili e termina")
    parser.add_argument("--filesystem", choices=["exfat", "ext4", "ntfs", "fat32"], default="exfat")
    parser.add_argument("--label", default="SSDUSB", help="Etichetta della nuova partizione")
    parser.add_argument("--discard", action="store_true", help="Esegue blkdiscard prima della nuova partizione, se supportato")
    parser.add_argument("--clean-only", action="store_true", help="Cancella firme e tabella partizioni senza formattare")
    parser.add_argument("--force-unmount", action="store_true", help="Smonta automaticamente partizioni montate sul device")
    parser.add_argument("--allow-non-usb", action="store_true", help="Permette dischi non USB. Pericoloso")
    parser.add_argument("--verify-only", action="store_true", help="Non modifica nulla: verifica layout, mount, test scrittura e log recenti")
    parser.add_argument("--no-verify", action="store_true", help="Non esegue verifica finale dopo --execute")
    parser.add_argument("--write-test-mib", type=int, default=64, help="Dimensione test scrittura/lettura in MiB. 0 per disabilitare")
    parser.add_argument("--kernel-since", default="10 minutes ago", help="Intervallo log kernel da controllare nella verifica")
    parser.add_argument("--execute", action="store_true", help="Esegue davvero. Senza questo flag mostra solo il piano")
    parser.add_argument("--i-understand-data-loss", action="store_true", help="Conferma che tutti i dati saranno persi")
    parser.add_argument("--confirm-device", help="Nome device da confermare, es. sdc")
    args = parser.parse_args(argv)

    if args.list:
        return list_devices()
    if not args.device:
        parser.error("specifica un device oppure usa --list")

    device = require_block_disk(args.device)
    data = lsblk_json(device)
    nodes = flatten_nodes(data)
    validate(args, device, nodes)
    if args.verify_only:
        return verify_device(device, args.filesystem, args.label, args.write_test_mib, args.kernel_since)

    steps = build_steps(args, device, nodes)
    print(render_plan(device, nodes, steps, args))

    if not args.execute:
        print("\nDry-run: nessuna modifica eseguita. Aggiungi --execute con le conferme richieste per procedere.")
        return 0

    results = execute_steps(steps)
    code = print_results(results)
    if code == 0 and not args.clean_only:
        actual_part = find_first_partition(device)
        print(f"\nRipristino completato. Nuova partizione: {actual_part}")
        if not args.no_verify:
            print("\nVerifica finale:")
            return verify_device(device, args.filesystem, args.label, args.write_test_mib, args.kernel_since)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
