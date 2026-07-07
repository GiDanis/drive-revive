# Diagnostica SSD esterno USB

Tool non distruttivo per capire se i problemi arrivano da SSD, enclosure USB, cavo/porta, filesystem o kernel driver.

## Requisiti consigliati

```bash
sudo apt install smartmontools nvme-cli e2fsprogs util-linux usbutils
```

`smartctl` e `dmesg` spesso richiedono `sudo` per mostrare tutti i dati.

## Uso rapido

Lista dischi collegati:

```bash
python3 disk_diagnose.py --list
```

Esegui diagnosi base, sostituendo `/dev/sdX` con il disco esterno intero, non con una partizione tipo `/dev/sdX1`:

```bash
sudo python3 disk_diagnose.py /dev/sdX
```

Il report viene scritto in `reports/disk_diagnose_<device>_<data>.md`.
Di default analizza solo i log kernel degli ultimi 30 minuti, per evitare falsi positivi da problemi vecchi gia' risolti.

## Controlli opzionali

Controllo filesystem in sola lettura sulle partizioni smontate:

```bash
sudo python3 disk_diagnose.py /dev/sdX --fsck-readonly
```

Analisi usando una finestra log diversa:

```bash
sudo python3 disk_diagnose.py /dev/sdX --kernel-since "10 minutes ago"
```

Analisi piu' storica del boot corrente:

```bash
sudo python3 disk_diagnose.py /dev/sdX --include-boot-logs
```

Self-test SMART breve, se il bridge USB lo supporta:

```bash
sudo python3 disk_diagnose.py /dev/sdX --smart-self-test short --i-understand-this-can-take-hours
```

Scansione superficie read-only. Puo' durare ore e stressa il disco, quindi usala solo dopo backup dei dati importanti:

```bash
sudo python3 disk_diagnose.py /dev/sdX --surface-scan --i-understand-this-can-take-hours
```

## Come leggere la sintesi

- `CRITICO` con SMART FAIL, settori pendenti/riallocati/non correggibili o `media_errors`: fai backup e considera il disco non affidabile.
- `WARN` con errori CRC, reset USB, UAS o I/O nel kernel ma SMART sano: spesso e' cavo, porta USB, alimentazione o enclosure M.2.
- SMART non disponibile: il bridge USB non passa i comandi diagnostici; prova altra enclosure o collega l'SSD internamente.
- `fsck -n` non ripara nulla, segnala solo problemi filesystem sulle partizioni smontate.
