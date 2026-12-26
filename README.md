# N board

N board is a Windows soundboard. It mixes your microphone with sound clips, or
with audio from one other app, and sends that mix into Discord, Valorant, Meet,
and similar apps through VB-Audio Virtual Cable.

## Features

- Play local audio files and YouTube or Instagram links from pad buttons
- Mix the pads with your real microphone
- Share one app, such as Spotify, into the same virtual cable
- Record system audio and save the clip as a new pad
- Global hotkeys for play/pause and recording
- Settings, pads, and window layout are saved between launches

## Requirements

- Windows 10 version 2004 or later, or Windows 11
- [VB-Audio Virtual Cable](https://vb-audio.com/Cable/)
- For running from source: Python 3.12 and the packages in `requirements.txt`

N board needs VB-Cable so Discord, Valorant, and other apps can hear the mix.
The N board installer does **not** install VB-Cable. Install that driver
yourself, as shown below.

## Install from a GitHub release

1. Open the [latest release](https://github.com/Nirbhay1199/N-Board/releases/latest).
2. Download `NBoard-Setup.exe`.
3. Run the installer and finish the setup wizard.
4. Install VB-Cable next, then reboot if Windows asks.

The release download is the installer only.

## Install VB-Cable

1. Download the Windows package from [https://vb-audio.com/Cable/](https://vb-audio.com/Cable/).
2. Unzip it to a folder.
3. Right-click `VBCABLE_Setup_x64.exe` and choose **Run as administrator**.
4. Click **Install Driver** and wait until setup says it finished.
5. Reboot the PC.

After the reboot, Windows should show these devices:

- **CABLE Input (VB-Audio Virtual Cable)** — playback
- **CABLE Output (VB-Audio Virtual Cable)** — recording

VB-Cable is donationware from VB-Audio. Credit and downloads stay on
[vb-audio.com](https://vb-audio.com/Cable/).

## Audio setup

VB-Cable shows up as two devices:

- **CABLE Input** is a playback device. N board writes the mix here.
- **CABLE Output** is a recording device. Discord, Valorant, and other apps
  read the mix from here.

In N board **Settings**:

| Setting | Choose |
|---|---|
| Microphone | Your real mic or headset |
| Output | **CABLE Input (VB-Audio Virtual Cable)** |
| Listen on | Your headphones or speakers |

In Discord, Valorant, or another voice app:

| Setting | Choose |
|---|---|
| Input / microphone | **CABLE Output (VB-Audio Virtual Cable)** |
| Output / speakers | Your headphones or headset |

Use headphones so game or call audio does not feed back into the mix.

In Valorant, open **Settings → Audio → Voice Chat**. Team voice is
push-to-talk, so hold that key while a clip plays if teammates should hear it.

## Run from source

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe soundboard.py
```

Settings, recordings, and the pad list are stored in `Downloads\NBoard`.

## Build the Windows app

```powershell
.\build.ps1
```

That creates `dist\NBoard.exe`. The script downloads FFmpeg and Deno into
`vendor\` if they are missing.

To build the installer, install [Inno Setup 6](https://jrsoftware.org/isdl.php)
and run:

```powershell
.\build-installer.ps1
```

That creates `dist\NBoard-Setup.exe`. The installer installs N board only.
Install VB-Cable separately.

## YouTube, Instagram, and browser cookies

Pads can use YouTube or Instagram links. N board uses
[yt-dlp](https://github.com/yt-dlp/yt-dlp) to resolve those links. If YouTube
asks for a signed-in session, N board may ask yt-dlp to read cookies from a
browser already installed on the PC, such as Edge, Chrome, or Firefox. Those
cookies stay on your machine and are used only to fetch the audio you added.

Only add links you have the right to play.

## License

N board is released under the [MIT License](LICENSE).

See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) for fonts, FFmpeg, Qt,
yt-dlp, and VB-Cable.
