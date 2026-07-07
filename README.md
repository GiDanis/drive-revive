# Drive Revive

Linux toolkit to diagnose, wipe, reformat and verify problematic external USB SSDs and drives.

Drive Revive was built for a problematic USB M.2 enclosure, but it is generic enough for common external drives. It focuses on two workflows:

- non-destructive diagnostics: SMART, USB bridge info, filesystem state, mount state and recent kernel storage errors;
- destructive restore: wipe stale signatures/partition tables, create a clean GPT, format one fresh partition and verify the result.

Important: this is not a file recovery tool. `disk_restore.py --execute` destroys data on the selected disk. It helps restore a drive to a usable clean state when data loss is acceptable.

## Tools

- `disk_diagnose.py`: read-only diagnostics and Markdown report generation.
- `disk_restore.py`: destructive cleanup/reformat with safety confirmations and optional verification.

Detailed docs:

- `README_disk_diagnose.md`
- `README_disk_restore.md`

## Requirements

Ubuntu/Debian:

```bash
sudo apt install util-linux parted gdisk exfatprogs ntfs-3g dosfstools e2fsprogs smartmontools nvme-cli usbutils
```

The scripts use only Python standard library modules. Python 3.10+ is recommended.

## Quick Start

List disks:

```bash
python3 disk_restore.py --list
```

Run a non-destructive diagnosis:

```bash
sudo python3 disk_diagnose.py /dev/sdX
```

Verify an already formatted external SSD without modifying it:

```bash
python3 disk_restore.py /dev/sdX --verify-only --filesystem exfat --label SSDUSB --write-test-mib 64
```

Dry-run a full destructive restore:

```bash
python3 disk_restore.py /dev/sdX --filesystem exfat --label SSDUSB --discard --force-unmount
```

Execute the destructive restore:

```bash
sudo python3 disk_restore.py /dev/sdX \
  --filesystem exfat \
  --label SSDUSB \
  --discard \
  --force-unmount \
  --execute \
  --i-understand-data-loss \
  --confirm-device sdX
```

Replace `/dev/sdX` and `--confirm-device sdX` with the real whole-disk device, for example `/dev/sdc` and `--confirm-device sdc`. Do not pass a partition such as `/dev/sdc1`.

If `blkdiscard` is not supported by the USB enclosure, repeat the command without `--discard`.

## Safety Features

- dry-run by default;
- refuses partitions and requires a whole disk;
- refuses the root filesystem device;
- refuses non-USB devices unless `--allow-non-usb` is explicitly used;
- requires root, `--execute`, `--i-understand-data-loss` and `--confirm-device <name>` before destructive operations;
- ignores local diagnostic reports in Git because they may contain hostnames, serial numbers and kernel logs;
- runs a post-restore verification by default: layout, label, mount, write/read test and recent kernel storage errors.

## Interpreting Results

- SMART FAIL, media errors or pending/reallocated sectors: back up immediately and replace the drive.
- SMART OK but kernel USB resets, UAS errors or CRC-like errors: suspect cable, USB port, power delivery or the enclosure bridge.
- SMART unavailable through USB: common with some bridges; try another enclosure or direct/internal connection.
- Filesystem dirty/inconsistent: repair with the native filesystem tool or wipe/reformat if data is not needed.

## License

MIT.
