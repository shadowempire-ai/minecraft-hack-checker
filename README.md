# Minecraft Hack Checker

A Windows desktop app that discovers standard Minecraft launcher mod folders,
lists every installed JAR, and identifies JARs matching a limited list of known
cheat-client names. It checks JAR filenames and Fabric, Quilt, and Forge metadata.

## Run

Install Python 3.10 or later, then open PowerShell in this folder and run:

```powershell
py -3 app.py
```

The app uses only Python's standard library. On startup it searches common
vanilla, PrismLauncher, MultiMC, PolyMC, FjordLauncher, HMCL, ATLauncher, BakaXL,
XMCL, Fast Client, TLauncher, SKLauncher, Legacy Launcher, LiquidBounce,
Badlion Client, Feather, Modrinth, GDLauncher, CurseForge, Technic, FTB, and
Lunar Client locations, including common custom-instance folders under the
Windows user profile. It also reads
official launcher profiles for custom game directories. Detected folders are
scanned automatically; the **Launcher folders** tab lists each detected
launcher path and its JAR and match counts. The location selector can scan all
detected folders or one selected launcher folder. All JAR mods are listed, with
possible client matches highlighted in red. **Browse...** can select another
Minecraft or `mods` folder.
Use **Save report...** to export the complete mod list, findings, and unreadable
JAR errors. Config and log files are not scanned.

## Windows installer

Install Inno Setup 6, then run `build.ps1` from PowerShell in this folder. The
build script installs the pinned PyInstaller build tool, creates a standalone
app, and packages it into `dist\installer\Minecraft-Hack-Checker-Setup.exe`.
The installer installs for the current Windows user, adds a Start menu
shortcut, and offers an optional desktop shortcut. It can be uninstalled from
Windows Settings. Python is not required on the target PC.

## Optional Discord report

To enable Discord reports, set the `MHC_DISCORD_WEBHOOK_URL` environment
variable to a webhook URL for a Discord channel you control. In PowerShell,
run the following with your webhook URL locally, then restart the app:

```powershell
setx MHC_DISCORD_WEBHOOK_URL "YOUR_DISCORD_WEBHOOK_URL"
```

Keep the webhook URL private and out of source control. If the variable is
unset, no Discord request is made. Reports are **not sent by default**: select
the per-scan Discord opt-in in the app to send that scan's report. The choice
clears after each scan. Recipients must configure their own webhook; the
installer does not contain yours. Discord receives a brief scan summary and
the full report as a `minecraft-hack-check-report.txt` attachment, including
full local paths, installed JAR filenames, findings, unreadable-file details,
and newly detected missing JAR paths. Review the report contents before
opting in. The app compares each completed scan with the prior inventory for that folder and
appends disappeared JAR paths to `%LOCALAPPDATA%\Minecraft Hack Checker\deleted-files.log`.
The first scan establishes a baseline; earlier deletions cannot be recovered.
This detects files no longer present in a scanned folder, which may have been
deleted, moved, or renamed. Folders that could not be fully scanned are skipped
for deletion comparison.
Configure a channel you trust with this information. The app does not upload
JAR contents. Delivery status or an error is shown in the app.

The launcher and client catalog is bundled and curated; the app does not search
Google or update the catalog online. It covers common locations and known client
names such as Aristois, BleachHack, Fast Client, FDPClient, Konas, LiquidBounce,
Kami Blue, Meteor, NightX, Novoline, Phobos, RusherHack, SalHack, Seppuku, and
ThunderHack. It is not exhaustive, and a name match is only a heuristic.
References include the [LiquidBounce project](https://github.com/CCBlueX/LiquidBounce),
[Wurst project](https://github.com/Wurst-Imperium/Wurst7),
[Meteor Client](https://meteorclient.com/),
[FDPClient](https://github.com/SkidderMC/FDPClient),
[NightX](https://github.com/Aspw-w/NightX-Client),
[ThunderHack](https://github.com/Pan4ur/ThunderHack-Recode),
[Konas archive](https://github.com/eralp232/KonasClient),
[KAMI Blue](https://github.com/kami-blue/client),
[Phobos](https://github.com/Wyatte-turtles/Clean_Phobos_1.5.4),
[RusherHack](https://rusherhack.org/),
[SalHack](https://github.com/hippopillow/creepy-salhack-recode),
[Lumina Client](https://github.com/stormcoph/LuminaClient), and
[PepsiMod](https://github.com/Team-Pepsi/pepsimod).

## Limitations

This is a local heuristic checker that does not alter Minecraft files; it is
not an anti-cheat system or antivirus. It only recognizes the names listed in
`app.py`; renamed, new, or modified clients may not be detected, and a name
match is not proof of cheating or malware. Review flagged files yourself. The
app does not upload or delete Minecraft files; it stores its own inventory and
deletion log locally.
Deleted-file tracking only detects JARs that disappear between completed scans
of the same folder; it is not real-time monitoring.
