# DuoSpeaker

Play your Windows laptop's sound through the laptop **and** your Android phone at the same time, in sync.

<p align="center">
  <img src="docs/player.png" width="270" alt="Player page in the phone app: album cover, song, wavy progress bar, music buttons and volume">
  &nbsp;&nbsp;
  <img src="docs/room.png" width="270" alt="Room page in the phone app: a map with the laptop in front of you and the phone behind you, and sliders below">
</p>

- **Louder, or surround.** Drag the phone to where it is in your room: beside the laptop, left, right, in front or behind you.
- **Music controls on the phone.** Cover, play/pause, skip and seek, in the app and in Android's media player.
- **Material You.** The app uses your phone's own colours on pitch black, and the laptop page matches.
- **Nothing runs when it's off.** Off ends the laptop program completely. The phone app closes when you leave it, unless you allow background playing; even then it closes after 5 minutes of silence.

The laptop has the same controls, side by side:

<p align="center"><img src="docs/laptop.png" width="760" alt="DuoSpeaker on the laptop, with the player on the left and the room map on the right"></p>

## What you need

- Windows 11 and Python 3.12
- A virtual speaker. DuoSpeaker looks for "Virtual Speakers for AudioRelay", which comes with [AudioRelay](https://audiorelay.net). For another one, pass `--sink "part of its name"`.
- An Android 8 or newer phone on the same WiFi (Android 12 or newer for your phone's own colours)

## Set up

1. Download this project (**Code**, then **Download ZIP**), unzip it and run `start.bat`. The first run installs what it needs, then opens DuoSpeaker.
2. Scan the QR code with your phone and install the app. Android will ask you to allow installs from your browser. You can also get the APK from [Releases](https://github.com/shakshat27/DuoSpeaker/releases/latest).
3. On the same phone page, tap **Open in the app** to pair.
4. Put the phone beside the laptop and tap **Match timing with beeps** on the Room page.

DuoSpeaker looks for speakers called "Speakers (Realtek". If yours have another name, pass `--speaker "part of its name"`.

While it runs, DuoSpeaker makes the virtual speaker your Windows output. Off puts your own speakers back. It also adds a Start menu shortcut and a `duospeaker:` link so the page can start it again; `.venv\Scripts\python duo.py --unregister` removes both.

## Open and close it on Windows

- **Open:** search for **DuoSpeaker** in the Start menu. It opens in its own window (or a browser tab, if your default browser isn't Chrome, Edge, Brave or Vivaldi).
- **While it runs:** there's an icon near the clock. You may find it under the **^** arrow. Click it for the window, or right-click for **Turn off**.
- **Close:** use the **On** switch or **Turn off** on the icon. Closing the window alone leaves the sound playing.

To keep it on the taskbar, right-click its icon there while the window is open and choose **Pin to taskbar**.

It doesn't start with Windows.

## Using it

| Control | What it does |
|---|---|
| **On / Off** | Off ends the laptop program. Turn it back on from the laptop window or the Start menu. |
| **Room map** | Drag either device around you. Drop one on the other, or tap **Side by side**, for both to play everything. |
| **Surround strength** | How different the two speakers sound from each other. |
| **Volume** | Your Windows volume. Phone and laptop also have their own sliders on the Room page. |
| **Match timing with beeps** | Lines the two speakers up, using the laptop's microphone. |
| **Fine-tune timing** | Nudges the phone earlier or later by ear. |
| **Buffer** | Higher is steadier on weak WiFi. Lower keeps video closer to the sound. |
| **Keep playing in the background** | Lets the phone app play with the screen off. |

## If something's wrong

- **The phone can't connect:** check that both are on the same WiFi, and that Windows Firewall allows Python on private networks (port 8765).
- **You hear an echo:** run **Match timing with beeps**, then adjust **Fine-tune timing**.
- **The phone stutters or goes silent:** put it on 5 GHz WiFi, or move closer to the router. 2.4 GHz is often too crowded.
- **It still crackles now and then:** raise **Buffer**.
- **The beeps aren't heard:** turn both devices up, put them close together, and keep the room quiet.
- **The laptop is silent after a crash:** run `.venv\Scripts\python duo.py --restore` to get your normal speakers back.

## How it stays in sync

The laptop captures what the virtual speaker plays, numbers every sample, and sends it to the phone. Both sides work out which sample should be audible right now from the laptop's clock, play it a fraction of a second later, and adjust their speed by up to 0.4% to stay on it. The beep test measures the gap that's left with the laptop's microphone.

That short delay means video can look slightly out of step. Lower **Buffer** to reduce it.

## Privacy

Everything stays on your WiFi. The phone needs the pairing key from the QR code, but the sound itself isn't encrypted, so use it on a network you trust.

## Build the Android app

`DuoSpeaker.apk` is included. To build it yourself, unpack a JDK 17 into `.tools/jdk`, Android build-tools 35 into `.tools/build` and the android-35 platform into `.tools/platform`, then run `.venv\Scripts\python android\build.py`. The first build makes your own signing key, `signing.jks`. Keep it private, and uninstall the included app before installing your build.

---

Made with ❤️ by [Akshat Sharma](https://github.com/shakshat27)
