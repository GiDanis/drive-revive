#!/usr/bin/env python3
"""Non-destructive diagnostics for USB/external SSDs on Linux."""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import shutil
import stat
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any


ERROR_PATTERNS = [
    "i/o error",
    "buffer i/o error",
    "blk_update_request",
    "critical medium error",
    "medium error",
    "uncorrectable",
    "failed command",
    "uas_eh_abort_handler",
    "uas_eh_device_reset_handler",
    "reset superspeed",
    "reset high-speed",
    "device offline",
    "not ready",
    "rejecting i/o",
    "volume is dirty",
    "chkdsk",
]

SMART_ATTR_NAMES = {
    "Reallocated_Sector_Ct": "Settori riallocati",
    "Current_Pending_Sector": "Settori pendenti",
    "Offline_Uncorrectable": "Settori non correggibili offline",
    "UDMA_CRC_Error_Count": "Errori CRC UDMA",
    "CRC_Error_Count": "Errori CRC",
    "Media_Wearout_Indicator": "Indicatore usura media",
    "Wear_Leveling_Count": "Wear leveling",
    "Percentage_Used": "Percentuale usata",
    "Available_Reservd_Space": "Spazio riservato disponibile",
}


@dataclass
class CommandResult:
    command: list[str]
    returncode: int | None
    stdout: str
    stderr: str
    skipped: bool = False


def run_command(command: list[str], timeout: int = 45) -> CommandResult:
    if not shutil.which(command[0]):
        return CommandResult(command, None, "", f"Comando non trovato: {command[0]}", skipped=True)
    try:
        proc = subprocess.run(
            command,
            check=False,
            text=True,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=timeout,
        )
    except subprocess.TimeoutExpired as exc:
        return CommandResult(command, None, exc.stdout or "", exc.stderr or "Timeout", skipped=True)
    except PermissionError as exc:
        return CommandResult(command, None, "", str(exc), skipped=True)
    return CommandResult(command, proc.returncode, proc.stdout, proc.stderr)


def command_to_text(result: CommandResult) -> str:
    status = "skipped" if result.skipped else str(result.returncode)
    text = [f"$ {' '.join(result.command)}", f"exit: {status}"]
    if result.stdout.strip():
        text.extend(["stdout:", truncate_text(result.stdout.rstrip())])
    if result.stderr.strip():
        text.extend(["stderr:", truncate_text(result.stderr.rstrip())])
    return "\n".join(text)


def truncate_text(text: str, max_lines: int = 350, max_chars: int = 30000) -> str:
    lines = text.splitlines()
    truncated = False
    if len(lines) > max_lines:
        lines = lines[:max_lines]
        truncated = True
    rendered = "\n".join(lines)
    if len(rendered) > max_chars:
        rendered = rendered[:max_chars]
        truncated = True
    if truncated:
        rendered += "\n... output troncato nel report ..."
    return rendered


def require_block_device(device: str) -> Path:
    path = Path(device).resolve()
    if not str(path).startswith("/dev/"):
        raise SystemExit(f"Il device deve stare sotto /dev, ricevuto: {device}")
    if not path.exists():
        raise SystemExit(f"Device non trovato: {path}")
    if not stat.S_ISBLK(os.stat(path).st_mode):
        raise SystemExit(f"Il path non sembra un device a blocchi: {path}")
    return path


def parse_json_output(result: CommandResult) -> Any | None:
    if result.returncode not in (0, 2, 4, 64):
        return None
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError:
        return None


def get_lsblk(device: Path) -> tuple[CommandResult, dict[str, Any] | None]:
    result = run_command(["lsblk", "--json", "--output-all", str(device)])
    data = parse_json_output(result)
    if isinstance(data, dict):
        return result, data
    return result, None


def flatten_lsblk_nodes(data: dict[str, Any] | None) -> list[dict[str, Any]]:
    nodes: list[dict[str, Any]] = []

    def visit(node: dict[str, Any]) -> None:
        nodes.append(node)
        for child in node.get("children") or []:
            visit(child)

    for node in (data or {}).get("blockdevices", []):
        visit(node)
    return nodes


def device_identity(nodes: list[dict[str, Any]], device: Path) -> dict[str, str]:
    root = nodes[0] if nodes else {}
    return {
        "device": str(device),
        "name": str(root.get("name") or device.name),
        "model": str(root.get("model") or "").strip(),
        "serial": str(root.get("serial") or "").strip(),
        "wwn": str(root.get("wwn") or "").strip(),
        "transport": str(root.get("tran") or "").strip(),
        "size": str(root.get("size") or "").strip(),
        "rota": str(root.get("rota") or "").strip(),
        "type": str(root.get("type") or "").strip(),
    }


def smartctl_candidates(device: Path) -> list[list[str]]:
    base = ["smartctl", "--json=c", "-x"]
    candidates = [base + [str(device)]]
    for dev_type in ("sat", "scsi", "sntjmicron", "sntrealtek", "sntasmedia", "usbjmicron"):
        candidates.append(base + ["-d", dev_type, str(device)])
    return candidates


def collect_smart(device: Path) -> tuple[CommandResult | None, dict[str, Any] | None, list[CommandResult]]:
    attempts: list[CommandResult] = []
    if not shutil.which("smartctl"):
        result = CommandResult(["smartctl"], None, "", "Comando non trovato: smartctl", skipped=True)
        return result, None, [result]
    for command in smartctl_candidates(device):
        result = run_command(command, timeout=90)
        attempts.append(result)
        data = parse_json_output(result)
        messages = data.get("messages") if isinstance(data, dict) else []
        first_message = messages[0].get("string", "") if messages else ""
        if isinstance(data, dict) and data.get("smartctl") and not first_message.lower().startswith("unknown usb bridge"):
            return result, data, attempts
    return (attempts[-1] if attempts else None), None, attempts


def collect_nvme(device: Path) -> list[CommandResult]:
    if not device.name.startswith("nvme"):
        return []
    return [
        run_command(["nvme", "smart-log", str(device)]),
        run_command(["nvme", "error-log", str(device)]),
    ]


def collect_usb_info(device: Path) -> list[CommandResult]:
    return [
        run_command(["udevadm", "info", "--query=all", "--name", str(device)]),
        run_command(["lsusb", "-t"]),
    ]


def collect_kernel_logs(identity: dict[str, str], since: str, include_boot_logs: bool) -> tuple[CommandResult, list[str]]:
    result = run_command(["journalctl", "-k", "--since", since, "--no-pager"], timeout=30)
    if result.returncode != 0 and include_boot_logs:
        result = run_command(["journalctl", "-k", "-b", "--no-pager"], timeout=30)
    if result.returncode != 0:
        result = run_command(["dmesg", "--ctime", "--color=never"], timeout=30)
    haystacks = [identity.get("name", ""), identity.get("model", ""), identity.get("serial", ""), identity.get("device", "")]
    haystacks = [h.lower() for h in haystacks if h]
    selected: list[str] = []
    for line in result.stdout.splitlines():
        lower = line.lower()
        if any(token and token in lower for token in haystacks) or any(pattern in lower for pattern in ERROR_PATTERNS):
            selected.append(line)
    return result, selected[-300:]


def collect_partition_checks(nodes: list[dict[str, Any]], do_fsck: bool) -> list[CommandResult]:
    results: list[CommandResult] = []
    for node in nodes:
        if node.get("type") != "part":
            continue
        name = node.get("name")
        if not name:
            continue
        part = f"/dev/{name}"
        mountpoints = [m for m in (node.get("mountpoints") or []) if m]
        results.append(run_command(["findmnt", "--noheadings", "--output", "TARGET,SOURCE,FSTYPE,OPTIONS", part]))
        if do_fsck:
            if mountpoints:
                results.append(CommandResult(["fsck", "-n", part], None, "", "Saltato: partizione montata", skipped=True))
            else:
                results.append(run_command(["fsck", "-n", part], timeout=600))
    return results


def collect_surface_scan(device: Path, enabled: bool, confirmed: bool) -> CommandResult | None:
    if not enabled:
        return None
    if not confirmed:
        return CommandResult(
            ["badblocks", "-sv", str(device)],
            None,
            "",
            "Saltato: aggiungi --i-understand-this-can-take-hours per avviare la scansione read-only",
            skipped=True,
        )
    return run_command(["badblocks", "-sv", str(device)], timeout=60 * 60 * 24)


def collect_self_test(device: Path, test: str | None, confirmed: bool) -> CommandResult | None:
    if not test:
        return None
    if not confirmed:
        return CommandResult(
            ["smartctl", "-t", test, str(device)],
            None,
            "",
            "Saltato: aggiungi --i-understand-this-can-take-hours per avviare il self-test SMART",
            skipped=True,
        )
    return run_command(["smartctl", "-t", test, str(device)], timeout=60)


def smart_attrs(data: dict[str, Any] | None) -> dict[str, int | str]:
    attrs: dict[str, int | str] = {}
    table = (((data or {}).get("ata_smart_attributes") or {}).get("table") or [])
    for attr in table:
        name = attr.get("name")
        if name in SMART_ATTR_NAMES:
            raw = attr.get("raw", {}).get("value")
            attrs[name] = raw if raw is not None else attr.get("value", "")
    nvme = (data or {}).get("nvme_smart_health_information_log") or {}
    for key in (
        "critical_warning",
        "temperature",
        "available_spare",
        "available_spare_threshold",
        "percentage_used",
        "media_errors",
        "num_err_log_entries",
        "unsafe_shutdowns",
    ):
        if key in nvme:
            attrs[key] = nvme[key]
    return attrs


def smart_health(data: dict[str, Any] | None) -> str:
    if not data:
        return "non disponibile"
    passed = ((data.get("smart_status") or {}).get("passed"))
    if passed is True:
        return "PASS"
    if passed is False:
        return "FAIL"
    return "sconosciuto"


def int_value(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def build_findings(
    identity: dict[str, str],
    nodes: list[dict[str, Any]],
    smart_data: dict[str, Any] | None,
    kernel_lines: list[str],
    command_results: list[CommandResult],
) -> list[tuple[str, str]]:
    findings: list[tuple[str, str]] = []
    health = smart_health(smart_data)
    attrs = smart_attrs(smart_data)
    current_fstypes = {str(node.get("fstype") or "").lower() for node in nodes}

    if health == "FAIL":
        findings.append(("CRITICO", "SMART segnala stato FAIL: fai subito backup e non usare il disco per dati unici."))
    elif health == "non disponibile":
        findings.append(("WARN", "SMART non disponibile: il bridge USB potrebbe non esporre i dati del disco."))

    for key in ("Reallocated_Sector_Ct", "Current_Pending_Sector", "Offline_Uncorrectable"):
        value = int_value(attrs.get(key))
        if value and value > 0:
            findings.append(("CRITICO", f"{SMART_ATTR_NAMES[key]} = {value}: possibili celle/settori instabili."))

    for key in ("UDMA_CRC_Error_Count", "CRC_Error_Count"):
        value = int_value(attrs.get(key))
        if value and value > 0:
            findings.append(("WARN", f"{SMART_ATTR_NAMES[key]} = {value}: spesso indica cavo, porta USB o enclosure difettoso."))

    media_errors = int_value(attrs.get("media_errors"))
    if media_errors and media_errors > 0:
        findings.append(("CRITICO", f"NVMe media_errors = {media_errors}: errori fisici/di lettura rilevati dal controller."))

    percentage_used = int_value(attrs.get("percentage_used"))
    if percentage_used is not None and percentage_used >= 90:
        findings.append(("WARN", f"NVMe percentage_used = {percentage_used}%: SSD vicino o oltre la vita stimata."))

    temp = int_value(attrs.get("temperature"))
    if temp is not None and temp >= 70:
        findings.append(("WARN", f"Temperatura NVMe {temp} C: possibile throttling o enclosure poco dissipante."))

    active_patterns = ERROR_PATTERNS
    if "ntfs" not in current_fstypes:
        active_patterns = [pattern for pattern in ERROR_PATTERNS if pattern not in {"volume is dirty", "chkdsk"}]
    error_lines = [line for line in kernel_lines if any(pattern in line.lower() for pattern in active_patterns)]
    ntfs_dirty_lines = [line for line in kernel_lines if "volume is dirty" in line.lower() or "chkdsk" in line.lower()]
    if ntfs_dirty_lines and "ntfs" in current_fstypes:
        findings.append(("WARN", "La partizione NTFS risulta dirty: avvia Windows e fai chkdsk prima di rimontarla in scrittura."))
    elif ntfs_dirty_lines:
        findings.append(("INFO", "Sono presenti vecchi log NTFS dirty, ma il disco ora non contiene partizioni NTFS."))
    if error_lines:
        findings.append(("WARN", f"Log kernel contiene {len(error_lines)} righe sospette su USB/I/O/reset."))
        if any("uas" in line.lower() for line in error_lines):
            findings.append(("WARN", "Compaiono errori UAS: prova altra porta/cavo/enclosure o disabilitazione UAS per quel bridge."))

    skipped = [r for r in command_results if r.skipped]
    if skipped:
        findings.append(("INFO", f"{len(skipped)} controlli saltati o non disponibili; installa i tool mancanti e/o esegui con sudo."))

    if identity.get("transport") == "usb" and health == "PASS" and error_lines:
        findings.append(("INFO", "SMART OK ma kernel con reset/errori: il problema e' probabilmente collegamento USB/enclosure, non NAND SSD."))

    if not findings:
        findings.append(("OK", "Nessun problema evidente nei controlli raccolti. Se il difetto persiste, esegui self-test e surface scan."))
    return findings


def markdown_section(title: str, body: str) -> str:
    return f"\n## {title}\n\n{body.strip()}\n"


def render_report(
    identity: dict[str, str],
    findings: list[tuple[str, str]],
    smart_data: dict[str, Any] | None,
    kernel_lines: list[str],
    command_results: list[CommandResult],
    kernel_window: str,
) -> str:
    now = dt.datetime.now().isoformat(timespec="seconds")
    lines = ["# Report diagnostica disco", "", f"Generato: `{now}`"]

    ident = "\n".join(f"- `{key}`: `{value or '-'}`" for key, value in identity.items())
    lines.append(markdown_section("Identita'", ident))

    summary = "\n".join(f"- **{level}**: {message}" for level, message in findings)
    lines.append(markdown_section("Sintesi", summary))

    attrs = smart_attrs(smart_data)
    smart_lines = [f"- Stato SMART: `{smart_health(smart_data)}`"]
    for key, value in attrs.items():
        label = SMART_ATTR_NAMES.get(key, key)
        smart_lines.append(f"- `{label}`: `{value}`")
    lines.append(markdown_section("SMART", "\n".join(smart_lines)))

    if kernel_lines:
        lines.append(markdown_section(f"Log kernel rilevanti ({kernel_window})", "```text\n" + "\n".join(kernel_lines[-120:]) + "\n```"))
    else:
        lines.append(markdown_section(f"Log kernel rilevanti ({kernel_window})", "Nessuna riga rilevante raccolta."))

    raw = "\n\n".join(command_to_text(result) for result in command_results)
    lines.append(markdown_section("Output comandi", "```text\n" + raw + "\n```"))

    lines.append(
        markdown_section(
            "Lettura rapida",
            "\n".join(
                [
                    "- Settori riallocati/pendenti/non correggibili o NVMe media_errors > 0: backup immediato e sostituzione consigliata.",
                    "- Errori CRC, reset USB o UAS con SMART sano: prova cavo corto, altra porta, alimentazione migliore o altra enclosure.",
                    "- SMART non disponibile via USB: il bridge non passa i comandi; prova `smartctl -d sat` manualmente o collega il disco internamente.",
                    "- `fsck -n` non ripara nulla: segnala solo problemi filesystem sulle partizioni smontate.",
                ]
            ),
        )
    )
    return "\n".join(lines).rstrip() + "\n"


def list_devices() -> int:
    result = run_command(["lsblk", "-o", "NAME,PATH,MODEL,SERIAL,SIZE,TRAN,TYPE,MOUNTPOINTS"])
    print(result.stdout or result.stderr)
    return 0 if result.returncode == 0 else 1


def default_output_path(device: Path) -> Path:
    stamp = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
    safe = re.sub(r"[^A-Za-z0-9_.-]+", "_", device.name)
    return Path("reports") / f"disk_diagnose_{safe}_{stamp}.md"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Diagnostica non distruttiva per SSD/HDD esterni USB su Linux.")
    parser.add_argument("device", nargs="?", help="Device da analizzare, es. /dev/sda o /dev/nvme0n1")
    parser.add_argument("--list", action="store_true", help="Mostra i device disponibili e termina")
    parser.add_argument("--output", type=Path, help="File report Markdown. Default: reports/disk_diagnose_<device>_<data>.md")
    parser.add_argument("--fsck-readonly", action="store_true", help="Esegue fsck -n solo sulle partizioni smontate")
    parser.add_argument("--kernel-since", default="30 minutes ago", help="Finestra log kernel da analizzare, es. '10 minutes ago' o '2026-07-07 20:00'")
    parser.add_argument("--include-boot-logs", action="store_true", help="Se journalctl --since fallisce, prova tutti i log del boot corrente")
    parser.add_argument("--surface-scan", action="store_true", help="Esegue badblocks read-only sull'intero device. Puo' durare ore")
    parser.add_argument("--smart-self-test", choices=["short", "long"], help="Avvia self-test SMART. Non attende la fine del test")
    parser.add_argument(
        "--i-understand-this-can-take-hours",
        action="store_true",
        help="Conferma esplicita per surface scan o self-test SMART",
    )
    args = parser.parse_args(argv)

    if args.list:
        return list_devices()
    if not args.device:
        parser.error("specifica un device oppure usa --list")

    device = require_block_device(args.device)
    output = args.output or default_output_path(device)

    lsblk_result, lsblk_data = get_lsblk(device)
    nodes = flatten_lsblk_nodes(lsblk_data)
    identity = device_identity(nodes, device)
    smart_result, smart_data, smart_attempts = collect_smart(device)
    nvme_results = collect_nvme(device)
    usb_results = collect_usb_info(device)
    dmesg_result, kernel_lines = collect_kernel_logs(identity, args.kernel_since, args.include_boot_logs)
    partition_results = collect_partition_checks(nodes, args.fsck_readonly)
    surface_result = collect_surface_scan(device, args.surface_scan, args.i_understand_this_can_take_hours)
    self_test_result = collect_self_test(device, args.smart_self_test, args.i_understand_this_can_take_hours)

    command_results: list[CommandResult] = [lsblk_result, *smart_attempts, *nvme_results, *usb_results, dmesg_result, *partition_results]
    if surface_result:
        command_results.append(surface_result)
    if self_test_result:
        command_results.append(self_test_result)
    if smart_result and smart_result not in command_results:
        command_results.append(smart_result)

    findings = build_findings(identity, nodes, smart_data, kernel_lines, command_results)
    report = render_report(identity, findings, smart_data, kernel_lines, command_results, args.kernel_since)

    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(report, encoding="utf-8")
    print(f"Report scritto: {output}")
    for level, message in findings:
        print(f"[{level}] {message}")
    return 2 if any(level == "CRITICO" for level, _ in findings) else 0


if __name__ == "__main__":
    raise SystemExit(main())
