# Ripristino e pulizia SSD esterno

Tool distruttivo per riportare un SSD/HDD esterno a uno stato pulito: smonta le partizioni, cancella firme filesystem e tabella partizioni, opzionalmente esegue TRIM/discard, crea una nuova GPT e formatta una singola partizione.

Di default fa solo dry-run e non modifica nulla. Dopo un ripristino reale esegue anche una verifica finale con controllo layout, mount, test scrittura/lettura e log kernel recenti.

## Requisiti

```bash
sudo apt install util-linux parted gdisk exfatprogs ntfs-3g dosfstools e2fsprogs
```

Per uso misto Windows/Linux/macOS usa `exfat`. Per solo Linux usa `ext4`. Per uso Windows classico usa `ntfs`.

## Lista dischi

```bash
python3 disk_restore.py --list
```

Ricontrolla sempre il device prima di eseguire. Negli esempi sotto uso `/dev/sdc`, ma sul tuo sistema potrebbe essere diverso.

## Simulazione sicura

```bash
python3 disk_restore.py /dev/sdc --filesystem exfat --label SSDUSB --discard --force-unmount
```

## Verifica senza modificare nulla

```bash
python3 disk_restore.py /dev/sdc --verify-only --filesystem exfat --label SSDUSB --write-test-mib 64
```

Se la partizione non e' gia' montata, esegui con `sudo` per permettere un mount temporaneo.

## Ripristino reale exFAT

Questo cancella tutti i dati su `/dev/sdc`.

```bash
sudo python3 disk_restore.py /dev/sdc \
  --filesystem exfat \
  --label SSDUSB \
  --discard \
  --force-unmount \
  --execute \
  --i-understand-data-loss \
  --confirm-device sdc
```

Se `blkdiscard` fallisce perche' l'enclosure non lo supporta, ripeti senza `--discard`.
La verifica finale puo' essere disattivata con `--no-verify`, ma normalmente conviene lasciarla attiva.

## Ripristino reale ext4

```bash
sudo python3 disk_restore.py /dev/sdc \
  --filesystem ext4 \
  --label SSDUSB \
  --discard \
  --force-unmount \
  --execute \
  --i-understand-data-loss \
  --confirm-device sdc
```

## Solo pulizia, senza nuova partizione

```bash
sudo python3 disk_restore.py /dev/sdc \
  --clean-only \
  --discard \
  --force-unmount \
  --execute \
  --i-understand-data-loss \
  --confirm-device sdc
```

## Protezioni incluse

- rifiuta partizioni tipo `/dev/sdc1`: vuole il disco intero `/dev/sdc`;
- rifiuta device che contengono `/`;
- rifiuta device non USB, salvo `--allow-non-usb`;
- richiede `sudo` per `--execute`;
- richiede `--i-understand-data-loss`;
- richiede `--confirm-device <nome>`, ad esempio `--confirm-device sdc`;
- senza `--execute` stampa solo il piano;
- `--verify-only` non cancella nulla e puo' essere usato per controlli periodici.
