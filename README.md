# SonosStreamer
PC to Sonos Streamer

A lightweight, low-latency Windows utility that streams live PC system audio (including FxSound EQ processing) directly to any Sonos speaker over Wi-Fi—with automatic audio routing, local speaker muting, hardware volume key sync, and system tray persistence.

Features

• Low-Latency Lossless WAV Streaming: Captures real-time Windows WASAPI loopback audio (1024-frame clock-locked PCM ring buffer with zero preroll) and serves a live audio/wav stream over HTTP directly to your Sonos speaker.
• Automatic Sonos Discovery & Control: Automatically scans your local Wi-Fi network via UPnP/SSDP to discover Sonos speakers, control playback (Play / Stop), and adjust volume.
• Smart FxSound EQ Integration:
	• Automatically detects whether FxSound.exe is running.
	• When FxSound is active, routes FxSound's EQ output into VB-CABLE (CABLE In 16ch) on Start Streaming, captures the EQ-processed stereo signal, and restores your exact previous speaker (Realtek, Headphones, Bluetooth, etc.) on Stop.
	• When FxSound is closed or not installed, automatically switches Windows playback off the virtual FxSound endpoint and streams directly from your active Windows speaker.
• Automatic VB-CABLE Driver Installer: Detects if VB-CABLE is missing on first launch and prompts to install the bundled VBCABLE_Setup_x64.exe driver automatically.
• Local PC Speaker Mute Lock: Automatically mutes physical/desk speakers while streaming so audio plays exclusively through your Sonos speaker, and unmutes them when stopped.
• Keyboard Volume & Mute Key Sync: Intercepts hardware Volume +, Volume -, and Mute media keys while streaming to control your Sonos speaker's volume and mute state directly.
• System Tray & Single-Instance Protection:
	• Minimizes cleanly to the Windows system tray (on minimize or close) with a live status icon and right-click On/Off toggle, Show Window, and Exit menu.
	• Enforces a single running instance and brings the existing window back to focus if launched again.
• Start with Windows & State Persistence: Optionally launches silently at Windows login (--autostart) and remembers your selected Sonos speaker, audio source, preferences, and active streaming state across restarts.

Requirements & Building from Source

• OS: Windows 10 / Windows 11 (x64)
• Python: 3.10+ (for running from source)
• Optional: FxSound & VB-CABLE Virtual Audio Device
