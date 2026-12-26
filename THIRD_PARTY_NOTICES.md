# Third-party notices

N board itself is licensed under the MIT License. See [LICENSE](LICENSE).

The project uses or can bundle the components below. Their licenses stay with
those components.

## Bundled or downloaded at build time

| Component | How it is used | License |
|---|---|---|
| [Space Grotesk](https://github.com/floriankarsten/space-grotesk) | UI font | [SIL Open Font License 1.1](Space_Grotesk/OFL.txt) |
| [FFmpeg](https://ffmpeg.org/) | Decode and trim audio | GPL, from the Windows build downloaded by `build.ps1` |
| [Deno](https://deno.com/) | Helper used by yt-dlp for some YouTube downloads | MIT |

`build.ps1` downloads a GPL Windows build of FFmpeg into `vendor/ffmpeg/`.
That folder is not stored in this repository. If you publish `NBoard.exe` or
`NBoard-Setup.exe`, you must also follow the FFmpeg GPL terms: keep the
copyright notice, and make the corresponding FFmpeg source available.

## Python packages

Installed from [requirements.txt](requirements.txt):

- NumPy — BSD-3-Clause
- sounddevice — MIT
- SoundCard — BSD-3-Clause
- yt-dlp — Unlicense
- PySide6 / Qt for Python — LGPL-3.0
- PyInstaller — GPL-2.0-or-later with a bootloader exception
- Pillow — HPND

## VB-Audio Virtual Cable

N board needs [VB-Audio Virtual Cable](https://vb-audio.com/Cable/) to send
audio into Discord, Valorant, and other apps. VB-Cable is donationware from
VB-Audio. It is **not** part of this repository and is **not** included in the
N board installer.

Download and install it from the official site. If you share the VB-Cable
package, keep it unmodified and credit [www.vb-cable.com](https://vb-audio.com/Cable/).
