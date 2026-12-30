import warnings
warnings.filterwarnings("ignore", category=UserWarning, module="pycaw")

import atexit
import ctypes
from ctypes import POINTER, c_int, c_uint, c_void_p, c_wchar_p
import json
import os
import socket
import struct
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk, messagebox
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import winreg

import comtypes
from comtypes import CLSCTX_ALL, COMMETHOD, GUID, CoInitialize, CoUninitialize, HRESULT, IUnknown
import numpy as np
from PIL import Image, ImageDraw
import pyaudiowpatch as pyaudio
import pystray
import soco
from pycaw.pycaw import (
    AudioUtilities,
    EDataFlow,
    ERole,
    IAudioEndpointVolume,
    IAudioSessionControl2,
    IAudioSessionManager2,
)

PORT = 8000
CHUNK_FRAMES = 512  # ~10.67ms per packet at 48kHz for minimal Python-side buffering
VK_VOLUME_MUTE = 0xAD
VK_VOLUME_DOWN = 0xAE
VK_VOLUME_UP = 0xAF

APP_DIR = os.path.dirname(os.path.abspath(sys.argv[0]))
BUNDLE_DIR = getattr(sys, "_MEIPASS", APP_DIR)
CONFIG_PATH = os.path.join(APP_DIR, "sonos_streamer_config.json")
ICON_PATH = os.path.join(BUNDLE_DIR, "icon.ico") if os.path.isfile(os.path.join(BUNDLE_DIR, "icon.ico")) else os.path.join(APP_DIR, "icon.ico")

RUN_REG_PATH = r"Software\Microsoft\Windows\CurrentVersion\Run"
RUN_REG_NAME = "PCToSonosStreamer"

STREAMING_ACTIVE = threading.Event()
SELECTED_DEVICE_INDEX = None
SELECTED_DEVICE_NAME = ""
LOG_CALLBACK = None


def log_msg(text):
    if LOG_CALLBACK:
        LOG_CALLBACK(text)


def load_config() -> dict:
    try:
        if os.path.isfile(CONFIG_PATH):
            with open(CONFIG_PATH, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception:
        pass
    return {}


def save_config(data: dict):
    try:
        existing = load_config()
        existing.update(data)
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(existing, f, indent=2)
    except Exception:
        pass


def get_windows_autostart() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_READ) as key:
            val, _ = winreg.QueryValueEx(key, RUN_REG_NAME)
            return bool(val)
    except FileNotFoundError:
        return False
    except Exception:
        return False


def set_windows_autostart(enable: bool):
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_REG_PATH, 0, winreg.KEY_SET_VALUE) as key:
            if enable:
                if getattr(sys, "frozen", False):
                    cmd = f'"{sys.executable}" --autostart'
                else:
                    py_dir = os.path.dirname(sys.executable)
                    pythonw = os.path.join(py_dir, "pythonw.exe")
                    exe = pythonw if os.path.isfile(pythonw) else sys.executable
                    script = os.path.abspath(__file__)
                    cmd = f'"{exe}" "{script}" --autostart'
                winreg.SetValueEx(key, RUN_REG_NAME, 0, winreg.REG_SZ, cmd)
                log_msg("Enabled Start with Windows.")
            else:
                try:
                    winreg.DeleteValue(key, RUN_REG_NAME)
                    log_msg("Disabled Start with Windows.")
                except FileNotFoundError:
                    pass
    except Exception as e:
        log_msg(f"Startup registry notice: {e}")


def is_fxsound_running() -> bool:
    try:
        out = subprocess.check_output(
            ["tasklist", "/FI", "IMAGENAME eq FxSound.exe"],
            stderr=subprocess.DEVNULL,
            creationflags=subprocess.CREATE_NO_WINDOW,
        ).decode("utf-8", errors="ignore")
        return "fxsound.exe" in out.lower()
    except Exception:
        return False


def get_local_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    finally:
        s.close()


CLSID_PolicyConfigClient = GUID("{870af99c-171d-4f9e-af0d-e63df40c2bc9}")


class IPolicyConfig(IUnknown):
    _iid_ = GUID("{f8679f50-850a-41cf-9c72-430f290290c8}")
    _methods_ = [
        COMMETHOD([], HRESULT, "GetMixFormat", (["in"], c_wchar_p, "pszDeviceName"), (["out"], POINTER(c_void_p), "ppFormat")),
        COMMETHOD([], HRESULT, "GetDeviceFormat", (["in"], c_wchar_p, "pszDeviceName"), (["in"], c_int, "bDefault"), (["out"], POINTER(c_void_p), "ppFormat")),
        COMMETHOD([], HRESULT, "ResetDeviceFormat", (["in"], c_wchar_p, "pszDeviceName")),
        COMMETHOD([], HRESULT, "SetDeviceFormat", (["in"], c_wchar_p, "pszDeviceName"), (["in"], c_void_p, "pEndpointFormat"), (["in"], c_void_p, "MixFormat")),
        COMMETHOD([], HRESULT, "GetProcessingPeriod", (["in"], c_wchar_p, "pszDeviceName"), (["in"], c_int, "bDefault"), (["out"], c_void_p, "pmftDefaultPeriod"), (["out"], c_void_p, "pmftMinimumPeriod")),
        COMMETHOD([], HRESULT, "SetProcessingPeriod", (["in"], c_wchar_p, "pszDeviceName"), (["in"], c_void_p, "pmftPeriod")),
        COMMETHOD([], HRESULT, "GetShareMode", (["in"], c_wchar_p, "pszDeviceName"), (["out"], c_void_p, "pMode")),
        COMMETHOD([], HRESULT, "SetShareMode", (["in"], c_wchar_p, "pszDeviceName"), (["in"], c_void_p, "mode")),
        COMMETHOD([], HRESULT, "GetPropertyValue", (["in"], c_wchar_p, "pszDeviceName"), (["in"], c_void_p, "key"), (["out"], c_void_p, "pv")),
        COMMETHOD([], HRESULT, "SetPropertyValue", (["in"], c_wchar_p, "pszDeviceName"), (["in"], c_void_p, "key"), (["in"], c_void_p, "pv")),
        COMMETHOD([], HRESULT, "SetDefaultEndpoint", (["in"], c_wchar_p, "pszDeviceName"), (["in"], c_uint, "role")),
        COMMETHOD([], HRESULT, "SetEndpointVisibility", (["in"], c_wchar_p, "pszDeviceName"), (["in"], c_int, "bVisible")),
    ]


class FxSoundSmartSwitch:
    """Detects FxSound's exact active output, routes EQ to CABLE In 16ch on Start, and locks restoration onto the exact prior speaker."""

    def __init__(self):
        self.hidden_devices = []
        self.previous_speaker_id = None
        self.previous_speaker_name = None
        self.cable_16ch_id = None
        atexit.register(self.restore)

    def _get_active_endpoints(self):
        enumerator = AudioUtilities.GetDeviceEnumerator()
        collection = enumerator.EnumAudioEndpoints(EDataFlow.eRender.value, 1)
        devices = []
        for i in range(collection.GetCount()):
            dev = collection.Item(i)
            try:
                wrapped = AudioUtilities.CreateDevice(dev)
                devices.append((dev, wrapped.id, wrapped.FriendlyName or ""))
            except Exception:
                pass
        return devices

    def _read_fxsound_saved_device(self, active_devices):
        """Parses FxSound.settings XML for the specifically selected output device (ignoring old device history)."""
        import xml.etree.ElementTree as ET

        settings_paths = [
            os.path.join(os.environ.get("APPDATA", ""), "FxSound", "FxSound.settings"),
            os.path.join(os.environ.get("LOCALAPPDATA", ""), "FxSound", "FxSound.settings"),
        ]
        for path in settings_paths:
            if not path or not os.path.isfile(path):
                continue
            try:
                tree = ET.parse(path)
                root = tree.getroot()
                selected_candidates = []

                for elem in root.iter():
                    # Check <VALUE name="outputDevice" val="..."/> or similar selected attributes
                    attr_name = (elem.attrib.get("name") or "").lower()
                    attr_val = (elem.attrib.get("val") or elem.text or "").strip()
                    if attr_val and any(k in attr_name for k in ("output", "device", "playback", "selected")):
                        selected_candidates.append(attr_val.lower())
                    if elem.attrib.get("selected") in ("1", "true", "True"):
                        for v in elem.attrib.values():
                            selected_candidates.append(v.lower())

                for cand in selected_candidates:
                    for _, did, name in active_devices:
                        low = name.lower()
                        if "fxsound" in low or "cable" in low:
                            continue
                        if (did and did.lower() in cand) or (low and low in cand):
                            return did, name
            except Exception:
                pass
        return None, None

    def _detect_fxsound_output_target(self, active_devices):
        # 1. Check live WASAPI audio sessions for FxSound.exe (works whenever audio was recently played)
        for dev, did, name in active_devices:
            low = name.lower()
            if "fxsound" in low or "cable" in low:
                continue
            try:
                mgr = dev.Activate(IAudioSessionManager2._iid_, CLSCTX_ALL, None).QueryInterface(IAudioSessionManager2)
                enum = mgr.GetSessionEnumerator()
                for s_idx in range(enum.GetCount()):
                    ctl = enum.GetSession(s_idx).QueryInterface(IAudioSessionControl2)
                    pid = ctl.GetProcessId()
                    if pid:
                        h_proc = ctypes.windll.kernel32.OpenProcess(0x1000, False, pid)
                        if h_proc:
                            buf = ctypes.create_unicode_buffer(260)
                            size = ctypes.c_uint(260)
                            ctypes.windll.kernel32.QueryFullProcessImageNameW(h_proc, 0, buf, ctypes.byref(size))
                            ctypes.windll.kernel32.CloseHandle(h_proc)
                            if "fxsound" in buf.value.lower():
                                return did, name
            except Exception:
                pass

        # 2. Check specifically selected output tag in FxSound.settings XML
        saved_id, saved_name = self._read_fxsound_saved_device(active_devices)
        if saved_id:
            return saved_id, saved_name

        # 3. Fallback: prefer Bluetooth/USB headphones first, then Realtek speakers, never monitor HDMI
        physical = [
            (did, name)
            for _, did, name in active_devices
            if "fxsound" not in name.lower() and "cable" not in name.lower()
        ]
        for priority_group in (("headphone", "bluetooth", "usb", "b21s"), ("realtek", "speaker")):
            for did, name in physical:
                if any(k in name.lower() for k in priority_group):
                    return did, name
        return physical[0] if physical else (None, None)

    def switch_to_cable(self):
        if not is_fxsound_running():
            log_msg("FxSound not running — streaming directly from Windows audio.")
            return False

        CoInitialize()
        try:
            active_devices = self._get_active_endpoints()
            policy = comtypes.CoCreateInstance(CLSID_PolicyConfigClient, interface=IPolicyConfig)

            if not any("16ch" in name.lower() for _, _, name in active_devices):
                log_msg("CABLE In 16ch not found — skipping FxSound switch.")
                return False

            prev_id, prev_name = self._detect_fxsound_output_target(active_devices)
            if prev_id:
                self.previous_speaker_id = prev_id
                self.previous_speaker_name = prev_name
                log_msg(f"Saved active speaker: {prev_name}")

            self.hidden_devices.clear()
            self.cable_16ch_id = None

            for _, did, name in active_devices:
                low = name.lower()
                if "fxsound" in low:
                    continue
                if "16ch" in low:
                    self.cable_16ch_id = did
                    continue
                try:
                    policy.SetEndpointVisibility(did, 0)
                    self.hidden_devices.append((did, name))
                except Exception:
                    pass

            log_msg("Switched FxSound -> CABLE In 16ch")
            return True
        except Exception as e:
            log_msg(f"FxSound switch notice: {e}")
            return False
        finally:
            CoUninitialize()

    def restore(self):
        if not self.hidden_devices and not self.previous_speaker_id:
            return
        CoInitialize()
        try:
            policy = comtypes.CoCreateInstance(CLSID_PolicyConfigClient, interface=IPolicyConfig)

            # 1. Unhide background devices first (while previous_speaker_id is still hidden)
            for did, _ in self.hidden_devices:
                if did == self.previous_speaker_id:
                    continue
                try:
                    policy.SetEndpointVisibility(did, 1)
                except Exception:
                    pass

            # 2. Hide CABLE In 16ch and re-enable it BEFORE unhiding your original speaker
            if self.cable_16ch_id:
                try:
                    policy.SetEndpointVisibility(self.cable_16ch_id, 0)
                    time.sleep(0.5)
                    policy.SetEndpointVisibility(self.cable_16ch_id, 1)
                except Exception:
                    pass

            time.sleep(0.4)

            # 3. Unhide your exact original speaker VERY LAST so it is the newest active device event
            if self.previous_speaker_id:
                try:
                    policy.SetEndpointVisibility(self.previous_speaker_id, 1)
                except Exception:
                    pass
                log_msg(f"Restored FxSound -> {self.previous_speaker_name}")

            self.hidden_devices.clear()
            self.previous_speaker_id = None
            self.previous_speaker_name = None
        except Exception as e:
            log_msg(f"FxSound restore notice: {e}")
        finally:
            CoUninitialize()

FX_AUTO = FxSoundSmartSwitch()

def ensure_windows_default_when_fxsound_off():
    """If FxSound.exe is NOT running, switches Windows default playback off dead FxSound Speakers onto a real speaker."""
    if is_fxsound_running():
        return
    CoInitialize()
    try:
        enumerator = AudioUtilities.GetDeviceEnumerator()
        cur_dev = enumerator.GetDefaultAudioEndpoint(EDataFlow.eRender.value, ERole.eMultimedia.value)
        cur_name = (AudioUtilities.CreateDevice(cur_dev).FriendlyName or "").lower()

        if "fxsound" in cur_name or "cable" in cur_name:
            collection = enumerator.EnumAudioEndpoints(EDataFlow.eRender.value, 1)
            candidates = []
            for i in range(collection.GetCount()):
                dev = collection.Item(i)
                try:
                    wrapped = AudioUtilities.CreateDevice(dev)
                    name = wrapped.FriendlyName or ""
                    low = name.lower()
                    if "fxsound" not in low and "cable" not in low:
                        candidates.append((wrapped.id, name))
                except Exception:
                    pass

            # Prefer headphones/speakers over monitor HDMI audio
            chosen = next(
                ((did, name) for did, name in candidates if any(k in name.lower() for k in ("headphone", "bluetooth", "usb", "realtek", "speaker"))),
                candidates[0] if candidates else None,
            )
            if chosen:
                policy = comtypes.CoCreateInstance(CLSID_PolicyConfigClient, interface=IPolicyConfig)
                for role in (0, 1, 2):
                    policy.SetDefaultEndpoint(chosen[0], role)
                log_msg(f"FxSound off — switched Windows audio -> {chosen[1]}")
    except Exception as e:
        log_msg(f"Default speaker switch notice: {e}")
    finally:
        CoUninitialize()

def set_physical_speakers_mute(mute: bool):
    CoInitialize()
    try:
        enumerator = AudioUtilities.GetDeviceEnumerator()
        collection = enumerator.EnumAudioEndpoints(EDataFlow.eRender.value, 1)
        muted_names = []

        for i in range(collection.GetCount()):
            dev = collection.Item(i)
            try:
                wrapped = AudioUtilities.CreateDevice(dev)
                name = wrapped.FriendlyName or ""
                if "fxsound" in name.lower() or "cable" in name.lower():
                    continue
                interface = dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
                volume = interface.QueryInterface(IAudioEndpointVolume)
                volume.SetMute(1 if mute else 0, None)
                muted_names.append(name)
            except Exception:
                pass

        if mute and muted_names:
            log_msg(f"Muted physical output: {', '.join(muted_names)}")
        elif not mute and muted_names:
            log_msg("Unmuted physical speakers.")
    except Exception as e:
        log_msg(f"Mute error: {e}")
    finally:
        CoUninitialize()


def create_streaming_wav_header(sample_rate, channels=2, bits_per_sample=16):
    byte_rate = sample_rate * channels * bits_per_sample // 8
    block_align = channels * bits_per_sample // 8
    max_data_size = 0x7FFFFFF0
    return struct.pack(
        "<4sI4s4sIHHIIHH4sI",
        b"RIFF",
        max_data_size + 36,
        b"WAVE",
        b"fmt ",
        16,
        1,
        channels,
        sample_rate,
        byte_rate,
        block_align,
        bits_per_sample,
        b"data",
        max_data_size,
    )


def to_stereo_int16_bytes(raw_bytes, in_channels):
    if not raw_bytes or in_channels <= 0:
        return b""
    if in_channels == 2:
        return raw_bytes
    samples = np.frombuffer(raw_bytes, dtype=np.int16)
    if in_channels == 1:
        return np.column_stack((samples, samples)).tobytes()
    valid_len = (len(samples) // in_channels) * in_channels
    if valid_len == 0:
        return b""
    return samples[:valid_len].reshape(-1, in_channels)[:, :2].tobytes()


class LowLatencyBroadcaster:
    """Click-free 1024-frame (~21.3ms) clock-locked PCM broadcaster without silence-drop clicks."""

    def __init__(self):
        self.clients = []
        self.lock = threading.Lock()
        self.thread = None
        self.sample_rate = 48000

    def start(self):
        if self.thread and self.thread.is_alive():
            return
        self.thread = threading.Thread(target=self._capture_loop, daemon=True)
        self.thread.start()

    def stop_and_wait(self):
        if self.thread and self.thread.is_alive():
            self.thread.join(timeout=1.5)

    def register_client(self):
        q = []
        cond = threading.Condition()
        with self.lock:
            self.clients.append((q, cond))
        return q, cond

    def unregister_client(self, client):
        with self.lock:
            if client in self.clients:
                self.clients.remove(client)

    def _broadcast(self, pcm_bytes):
        with self.lock:
            for q, cond in self.clients:
                with cond:
                    if len(q) >= 4:
                        q.pop(0)
                    q.append(pcm_bytes)
                    cond.notify()

    def _resolve_loopback_device(self, p):
        target_name = SELECTED_DEVICE_NAME.lower()
        loopbacks = list(p.get_loopback_device_info_generator())

        if "16ch" in target_name:
            for dev in loopbacks:
                if "16ch" in dev["name"].lower():
                    return dev

        for dev in loopbacks:
            if dev["name"].lower() in target_name or target_name.startswith(dev["name"].lower()):
                return dev

        if SELECTED_DEVICE_INDEX is not None:
            try:
                return p.get_device_info_by_index(SELECTED_DEVICE_INDEX)
            except Exception:
                pass

        return loopbacks[0] if loopbacks else None

    def _capture_loop(self):
        p = pyaudio.PyAudio()
        stream = None
        try:
            loopback = self._resolve_loopback_device(p)
            if not loopback:
                log_msg("Capture error: No loopback audio device found.")
                return

            self.sample_rate = int(loopback["defaultSampleRate"])
            in_channels = int(loopback["maxInputChannels"])
            bytes_per_chunk = CHUNK_FRAMES * 4
            silence_bytes = b"\x00" * bytes_per_chunk
            chunk_duration = CHUNK_FRAMES / float(self.sample_rate)

            ring = bytearray()
            ring_lock = threading.Lock()

            def audio_callback(in_data, frame_count, time_info, status):
                try:
                    stereo = to_stereo_int16_bytes(in_data, in_channels)
                    if stereo:
                        with ring_lock:
                            ring.extend(stereo)
                            max_ring = bytes_per_chunk * 4  # ~85ms smooth jitter cushion
                            if len(ring) > max_ring:
                                del ring[: len(ring) - max_ring]
                except Exception:
                    pass
                return (None, pyaudio.paContinue)

            stream = p.open(
                format=pyaudio.paInt16,
                channels=in_channels,
                rate=self.sample_rate,
                frames_per_buffer=CHUNK_FRAMES,
                input=True,
                input_device_index=loopback["index"],
                stream_callback=audio_callback,
            )
            stream.start_stream()
            log_msg(f"Capturing: {loopback['name']} ({self.sample_rate}Hz, {CHUNK_FRAMES}f)")

            start_time = time.perf_counter()
            chunks_sent = 0

            while STREAMING_ACTIVE.is_set():
                target_time = start_time + (chunks_sent * chunk_duration)
                now = time.perf_counter()
                if target_time > now:
                    time.sleep(target_time - now)

                out_chunk = None
                # Wait up to 6ms for incoming audio frame instead of injecting clicking silence
                for _ in range(3):
                    with ring_lock:
                        if len(ring) >= bytes_per_chunk:
                            out_chunk = bytes(ring[:bytes_per_chunk])
                            del ring[:bytes_per_chunk]
                            break
                    time.sleep(0.002)

                if out_chunk is None:
                    out_chunk = silence_bytes

                self._broadcast(out_chunk)
                chunks_sent += 1

        except Exception as e:
            log_msg(f"Capture error: {e}")
        finally:
            if stream is not None:
                try:
                    stream.stop_stream()
                    stream.close()
                except Exception:
                    pass
            p.terminate()

BROADCASTER = LowLatencyBroadcaster()


class LowLatencyHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def finish_request(self, request, client_address):
        request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        super().finish_request(request, client_address)


class AudioStreamHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.0"

    def _send_wav_headers(self):
        self.send_response(200)
        self.send_header("Content-Type", "audio/wav")
        self.send_header("Cache-Control", "no-cache, no-store")
        self.end_headers()

    def do_HEAD(self):
        if self.path != "/stream.wav" or not STREAMING_ACTIVE.is_set():
            self.send_response(404)
            self.end_headers()
            return
        self._send_wav_headers()

    def do_GET(self):
        log_msg("Sonos connected (512-frame WAV).")
        if self.path != "/stream.wav" or not STREAMING_ACTIVE.is_set():
            self.send_response(404)
            self.end_headers()
            return

        self._send_wav_headers()
        self.wfile.write(create_streaming_wav_header(BROADCASTER.sample_rate, channels=2))
        self.wfile.flush()

        client = BROADCASTER.register_client()
        q, cond = client
        try:
            while STREAMING_ACTIVE.is_set():
                with cond:
                    if not q:
                        cond.wait(timeout=0.05)
                    chunks = list(q)
                    q.clear()

                for pcm in chunks:
                    self.wfile.write(pcm)
                if chunks:
                    self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            if STREAMING_ACTIVE.is_set():
                log_msg("Sonos closed connection.")
        finally:
            BROADCASTER.unregister_client(client)

    def log_message(self, format, *args):
        pass


def draw_default_speaker_icon(bg_color=(55, 65, 81, 255)) -> Image.Image:
    img = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    draw.rounded_rectangle((4, 4, 60, 60), radius=14, fill=bg_color)
    draw.polygon([(16, 25), (25, 25), (35, 16), (35, 48), (25, 39), (16, 39)], fill=(255, 255, 255, 255))
    draw.arc((37, 22, 47, 42), start=-55, end=55, fill=(255, 255, 255, 255), width=3)
    draw.arc((41, 16, 55, 48), start=-55, end=55, fill=(255, 255, 255, 255), width=3)
    return img


def ensure_icon_ico_exists() -> str:
    """Uses existing icon.ico if present, otherwise generates a multi-size icon.ico file automatically."""
    if not os.path.isfile(ICON_PATH):
        try:
            base_img = draw_default_speaker_icon(bg_color=(37, 99, 235, 255))
            base_img.save(ICON_PATH, format="ICO", sizes=[(16, 16), (32, 32), (48, 48), (64, 64)])
        except Exception:
            pass
    return ICON_PATH


def get_tray_icon_image(active: bool = False) -> Image.Image:
    """Loads icon.ico for the system tray (adding a green live dot when streaming) or falls back to drawn icon."""
    ico_file = ensure_icon_ico_exists()
    if os.path.isfile(ico_file):
        try:
            img = Image.open(ico_file).convert("RGBA").resize((64, 64), Image.LANCZOS)
            if active:
                draw = ImageDraw.Draw(img)
                draw.ellipse((42, 42, 62, 62), fill=(22, 163, 74, 255), outline=(255, 255, 255, 255), width=3)
            return img
        except Exception:
            pass
    return draw_default_speaker_icon(bg_color=(22, 163, 74, 255) if active else (55, 65, 81, 255))

def ensure_vbcable_installed():
    """Checks if VB-CABLE is installed; if missing and bundled, prompts for UAC elevation and installs silently."""
    p = pyaudio.PyAudio()
    try:
        has_cable = any("vb-audio" in dev.get("name", "").lower() or "cable" in dev.get("name", "").lower()
                        for dev in p.get_loopback_device_info_generator())
    finally:
        p.terminate()

    if has_cable:
        return

    setup_exe = os.path.join(BUNDLE_DIR, "vbcable", "VBCABLE_Setup_x64.exe")
    if not os.path.isfile(setup_exe):
        return

    if messagebox.askyesno(
        "Install VB-CABLE Audio Driver",
        "VB-CABLE Virtual Audio Driver is required for FxSound EQ streaming and is not installed yet.\n\n"
        "Would you like to install it automatically now?",
    ):
        try:
            # ShellExecuteW with "runas" triggers Windows UAC prompt and runs VBCABLE_Setup_x64.exe -i -h silently
            ret = ctypes.windll.shell32.ShellExecuteW(None, "runas", setup_exe, "-i -h", os.path.dirname(setup_exe), 0)
            if ret > 32:
                time.sleep(4.0)  # Wait for Windows PnP driver registration
                messagebox.showinfo(
                    "VB-CABLE Installed",
                    "VB-CABLE driver installation completed!\nIf audio doesn't appear immediately, a quick PC restart may be needed.",
                )
        except Exception as e:
            messagebox.showerror("Driver Install Error", f"Could not run VB-CABLE installer:\n{e}")

class SonosStreamerApp:
    def __init__(self, root):
        global LOG_CALLBACK
        self.root = root
        self.root.title("PC to Sonos Streamer ~AG")
        self.root.geometry("460x535")
        self.root.resizable(False, False)

        self.apply_window_icon()

        self.cfg = load_config()
        self.speakers = {}
        self.audio_devices = {}
        self.active_speaker = None
        self.server = None
        self.vol_sync_thread = None
        self.tray_icon = None
        self.is_streaming_ui = False
        self.initial_resume_done = False

        LOG_CALLBACK = self.append_log_threadsafe

        self.start_http_server()
        self.start_wake_listener()
        self.build_ui()
        self.setup_tray_icon()
        ensure_vbcable_installed()
        self.load_audio_devices()
        self.discover_speakers()

        self.root.bind("<Unmap>", self.on_window_minimize)
        self.root.protocol("WM_DELETE_WINDOW", self.on_window_close_button)

        if "--autostart" in sys.argv and self.min_tray_var.get():
            self.root.after(50, self.root.withdraw)

    def apply_window_icon(self):
        """Sets icon.ico on the Tkinter window title bar and taskbar."""
        ico_file = ensure_icon_ico_exists()
        if os.path.isfile(ico_file):
            try:
                self.root.iconbitmap(default=ico_file)
            except Exception:
                pass

    def append_log_threadsafe(self, text):
        self.root.after(0, lambda: self._append_log(text))

    def _append_log(self, text):
        self.log_box.config(state=tk.NORMAL)
        self.log_box.insert(tk.END, f"> {text}\n")
        self.log_box.see(tk.END)
        self.log_box.config(state=tk.DISABLED)

    def start_http_server(self):
        self.server = LowLatencyHTTPServer(("0.0.0.0", PORT), AudioStreamHandler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def start_wake_listener(self):
        """Listens on localhost so launching a second instance restores the existing window from tray."""
        def _listen():
            try:
                srv = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
                srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                srv.bind(("127.0.0.1", WAKE_PORT))
                srv.listen(2)
                while True:
                    conn, _ = srv.accept()
                    try:
                        if conn.recv(16) == b"SHOW":
                            self.restore_from_tray()
                    finally:
                        conn.close()
            except Exception:
                pass

        threading.Thread(target=_listen, daemon=True).start()

    def save_current_settings(self, streaming_state=None):
        data = {
            "selected_speaker": self.speaker_var.get(),
            "selected_device": self.device_var.get(),
            "auto_fx": self.auto_fx_var.get(),
            "mute_pc": self.mute_pc_var.get(),
            "sync_vol": self.sync_vol_var.get(),
            "min_tray": self.min_tray_var.get(),
        }
        if streaming_state is not None:
            data["was_streaming"] = bool(streaming_state)
        save_config(data)

    def build_ui(self):
        main_frame = ttk.Frame(self.root, padding=16)
        main_frame.pack(fill=tk.BOTH, expand=True)

        ttk.Label(main_frame, text="Sonos Speaker:", font=("Segoe UI", 10, "bold")).pack(anchor=tk.W)
        speaker_row = ttk.Frame(main_frame)
        speaker_row.pack(fill=tk.X, pady=(4, 10))

        self.speaker_var = tk.StringVar()
        self.speaker_combo = ttk.Combobox(speaker_row, textvariable=self.speaker_var, state="readonly")
        self.speaker_combo.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 8))
        self.speaker_combo.bind("<<ComboboxSelected>>", self.on_speaker_selected)

        self.refresh_btn = ttk.Button(speaker_row, text="Refresh", width=10, command=self.discover_speakers)
        self.refresh_btn.pack(side=tk.RIGHT)

        ttk.Label(main_frame, text="PC Audio Capture Source:", font=("Segoe UI", 10, "bold")).pack(anchor=tk.W)
        self.device_var = tk.StringVar()
        self.device_combo = ttk.Combobox(main_frame, textvariable=self.device_var, state="readonly")
        self.device_combo.pack(fill=tk.X, pady=(4, 10))
        self.device_combo.bind("<<ComboboxSelected>>", self.on_device_selected)

        vol_header = ttk.Frame(main_frame)
        vol_header.pack(fill=tk.X)
        ttk.Label(vol_header, text="Sonos Volume:", font=("Segoe UI", 10, "bold")).pack(side=tk.LEFT)
        self.vol_label = ttk.Label(vol_header, text="--%")
        self.vol_label.pack(side=tk.RIGHT)

        self.vol_var = tk.IntVar(value=25)
        self.vol_slider = ttk.Scale(
            main_frame, from_=0, to=100, orient=tk.HORIZONTAL, variable=self.vol_var, command=self.on_volume_change
        )
        self.vol_slider.pack(fill=tk.X, pady=(4, 10))

        self.auto_fx_var = tk.BooleanVar(value=self.cfg.get("auto_fx", True))
        ttk.Checkbutton(
            main_frame,
            text="Auto-switch FxSound to CABLE In 16ch (if FxSound is running)",
            variable=self.auto_fx_var,
            command=self.save_current_settings,
        ).pack(anchor=tk.W, pady=(0, 4))

        self.mute_pc_var = tk.BooleanVar(value=self.cfg.get("mute_pc", True))
        ttk.Checkbutton(
            main_frame,
            text="Mute physical PC speakers while streaming",
            variable=self.mute_pc_var,
            command=self.on_mute_toggle,
        ).pack(anchor=tk.W, pady=(0, 4))

        self.sync_vol_var = tk.BooleanVar(value=self.cfg.get("sync_vol", True))
        ttk.Checkbutton(
            main_frame,
            text="Sync keyboard Volume +/- and Mute keys to Sonos",
            variable=self.sync_vol_var,
            command=self.save_current_settings,
        ).pack(anchor=tk.W, pady=(0, 4))

        self.min_tray_var = tk.BooleanVar(value=self.cfg.get("min_tray", True))
        ttk.Checkbutton(
            main_frame,
            text="Minimize to System Tray (on minimize or close)",
            variable=self.min_tray_var,
            command=self.save_current_settings,
        ).pack(anchor=tk.W, pady=(0, 4))

        self.autostart_var = tk.BooleanVar(value=get_windows_autostart())
        ttk.Checkbutton(
            main_frame,
            text="Start with Windows (and resume last state)",
            variable=self.autostart_var,
            command=self.on_autostart_toggle,
        ).pack(anchor=tk.W, pady=(0, 12))

        btn_frame = ttk.Frame(main_frame)
        btn_frame.pack(fill=tk.X, pady=(0, 10))

        self.start_btn = ttk.Button(btn_frame, text="Start Streaming", command=self.start_stream)
        self.start_btn.pack(side=tk.LEFT, fill=tk.X, expand=True, padx=(0, 6))

        self.stop_btn = ttk.Button(btn_frame, text="Stop", command=self.stop_stream, state=tk.DISABLED)
        self.stop_btn.pack(side=tk.RIGHT, fill=tk.X, expand=True, padx=(6, 0))

        self.log_box = tk.Text(main_frame, height=6, font=("Consolas", 8), state=tk.DISABLED, bg="#f4f4f4")
        self.log_box.pack(fill=tk.BOTH, expand=True)

    def on_autostart_toggle(self):
        set_windows_autostart(self.autostart_var.get())
        self.save_current_settings()

    def setup_tray_icon(self):
        menu = pystray.Menu(
            pystray.MenuItem(
                lambda item: f"Stream: {'ON (Click to Stop)' if self.is_streaming_ui else 'OFF (Click to Start)'}",
                self.on_tray_toggle_stream,
                checked=lambda item: self.is_streaming_ui,
            ),
            pystray.MenuItem("Show Window", self.restore_from_tray, default=True),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Exit", self.on_tray_exit),
        )
        self.tray_icon = pystray.Icon(
            "sonos_streamer",
            get_tray_icon_image(active=False),
            "PC to Sonos Streamer (Off)",
            menu,
        )
        threading.Thread(target=self.tray_icon.run, daemon=True).start()

    def _update_tray_state(self, active: bool):
        self.is_streaming_ui = active
        if self.tray_icon:
            try:
                self.tray_icon.icon = get_tray_icon_image(active=active)
                self.tray_icon.title = f"PC to Sonos Streamer ({'Streaming' if active else 'Off'})"
                self.tray_icon.update_menu()
            except Exception:
                pass

    def on_window_minimize(self, event):
        if event.widget is self.root and self.min_tray_var.get() and self.root.state() == "iconic":
            self.root.after(10, self.root.withdraw)

    def on_window_close_button(self):
        """Hides to system tray when Minimize to System Tray is checked; otherwise exits completely."""
        if self.min_tray_var.get():
            self.root.withdraw()
        else:
            self.exit_application()

    def restore_from_tray(self, icon=None, item=None):
        self.root.after(0, self._show_window)

    def _show_window(self):
        self.root.deiconify()
        self.root.state("normal")
        self.root.lift()
        self.root.focus_force()

    def on_tray_toggle_stream(self, icon=None, item=None):
        if self.is_streaming_ui:
            self.root.after(0, self.stop_stream)
        else:
            self.root.after(0, self.start_stream)

    def on_tray_exit(self, icon=None, item=None):
        self.root.after(0, self.exit_application)

    def start_windows_volume_sync(self):
        if self.vol_sync_thread and self.vol_sync_thread.is_alive():
            return

        def _sync_loop():
            CoInitialize()
            user32 = ctypes.windll.user32
            user32.GetAsyncKeyState(VK_VOLUME_MUTE)
            user32.GetAsyncKeyState(VK_VOLUME_DOWN)
            user32.GetAsyncKeyState(VK_VOLUME_UP)

            mute_was_down = False
            down_was_down = False
            up_was_down = False

            try:
                enumerator = AudioUtilities.GetDeviceEnumerator()
                collection = enumerator.EnumAudioEndpoints(EDataFlow.eRender.value, 1)

                physical_endpoints = []
                for i in range(collection.GetCount()):
                    dev = collection.Item(i)
                    try:
                        wrapped = AudioUtilities.CreateDevice(dev)
                        name = wrapped.FriendlyName or f"Device {i}"
                        if "fxsound" in name.lower() or "cable" in name.lower():
                            continue
                        interface = dev.Activate(IAudioEndpointVolume._iid_, CLSCTX_ALL, None)
                        ep_vol = interface.QueryInterface(IAudioEndpointVolume)
                        physical_endpoints.append((name, ep_vol))
                    except Exception:
                        pass

                current_sonos_vol = 25
                sonos_muted = False
                if self.active_speaker:
                    try:
                        current_sonos_vol = int(self.active_speaker.volume)
                        sonos_muted = bool(self.active_speaker.mute)
                    except Exception:
                        pass

                log_msg("Keyboard Volume +/- and Mute synced directly to Sonos.")

                while STREAMING_ACTIVE.is_set():
                    if not self.sync_vol_var.get() or not self.active_speaker:
                        time.sleep(0.1)
                        continue

                    m_state = user32.GetAsyncKeyState(VK_VOLUME_MUTE)
                    m_down = bool(m_state & 0x8000)
                    m_pressed = bool(m_state & 0x0001) or (m_down and not mute_was_down)
                    mute_was_down = m_down

                    d_state = user32.GetAsyncKeyState(VK_VOLUME_DOWN)
                    d_down = bool(d_state & 0x8000)
                    d_pressed = bool(d_state & 0x0001) or (d_down and not down_was_down)
                    down_was_down = d_down

                    u_state = user32.GetAsyncKeyState(VK_VOLUME_UP)
                    u_down = bool(u_state & 0x8000)
                    u_pressed = bool(u_state & 0x0001) or (u_down and not up_was_down)
                    up_was_down = u_down

                    if m_pressed:
                        sonos_muted = not sonos_muted
                        self.active_speaker.mute = sonos_muted
                        self.root.after(
                            0,
                            lambda m=sonos_muted, v=current_sonos_vol: self.vol_label.config(
                                text="Muted" if m else f"{v}%"
                            ),
                        )
                        log_msg("Sonos Muted" if sonos_muted else "Sonos Unmuted")

                    vol_delta = 0
                    if u_pressed:
                        vol_delta += 2
                    if d_pressed:
                        vol_delta -= 2

                    if vol_delta != 0:
                        if sonos_muted:
                            sonos_muted = False
                            self.active_speaker.mute = False

                        current_sonos_vol = max(0, min(100, current_sonos_vol + vol_delta))
                        self.active_speaker.volume = current_sonos_vol
                        self.root.after(0, lambda v=current_sonos_vol: self._sync_slider_ui(v))

                    if self.mute_pc_var.get():
                        for _, ep_vol in physical_endpoints:
                            try:
                                if not ep_vol.GetMute():
                                    ep_vol.SetMute(1, None)
                            except Exception:
                                pass

                    time.sleep(0.04)
            except Exception as e:
                log_msg(f"Volume sync notice: {e}")
            finally:
                CoUninitialize()

        self.vol_sync_thread = threading.Thread(target=_sync_loop, daemon=True)
        self.vol_sync_thread.start()

    def _sync_slider_ui(self, vol):
        self.vol_var.set(vol)
        self.vol_label.config(text=f"{vol}%")

    def _get_default_windows_speaker_name(self):
        CoInitialize()
        try:
            enumerator = AudioUtilities.GetDeviceEnumerator()
            dev = enumerator.GetDefaultAudioEndpoint(EDataFlow.eRender.value, ERole.eMultimedia.value)
            wrapped = AudioUtilities.CreateDevice(dev)
            return (wrapped.FriendlyName or "").lower()
        except Exception:
            return ""
        finally:
            CoUninitialize()

    def load_audio_devices(self):
        fx_running = is_fxsound_running()
        if not fx_running:
            ensure_windows_default_when_fxsound_off()

        p = pyaudio.PyAudio()
        try:
            self.audio_devices.clear()
            for dev in p.get_loopback_device_info_generator():
                label = f"{dev['name']} ({int(dev['defaultSampleRate'])}Hz)"
                self.audio_devices[label] = dev["index"]

            labels = list(self.audio_devices.keys())
            if labels:
                self.device_combo["values"] = labels
                saved_dev = self.cfg.get("selected_device", "")

                if fx_running:
                    if saved_dev and saved_dev in labels and ("16ch" in saved_dev.lower() or "fxsound" in saved_dev.lower()):
                        preferred_idx = labels.index(saved_dev)
                    else:
                        preferred_idx = next(
                            (i for i, name in enumerate(labels) if "16ch" in name.lower()),
                            next((i for i, name in enumerate(labels) if "fxsound" in name.lower()), 0),
                        )
                else:
                    # FxSound is OFF: never use saved CABLE/FxSound device; always use active real Windows speaker
                    default_spk = self._get_default_windows_speaker_name()
                    preferred_idx = next(
                        (i for i, name in enumerate(labels) if default_spk and default_spk in name.lower()),
                        next(
                            (
                                i
                                for i, name in enumerate(labels)
                                if "fxsound" not in name.lower() and "cable" not in name.lower()
                            ),
                            0,
                        ),
                    )
                    log_msg("FxSound not running — using active Windows speaker.")

                self.device_combo.current(preferred_idx)
                self.on_device_selected(save=False)
        finally:
            p.terminate()

    def on_device_selected(self, event=None, save=True):
        global SELECTED_DEVICE_INDEX, SELECTED_DEVICE_NAME
        SELECTED_DEVICE_NAME = self.device_var.get()
        SELECTED_DEVICE_INDEX = self.audio_devices.get(SELECTED_DEVICE_NAME)
        if save:
            self.save_current_settings()

    def discover_speakers(self):
        log_msg("Scanning Wi-Fi for Sonos speakers...")
        self.refresh_btn.config(state=tk.DISABLED)

        def scan():
            found = list(soco.discover(timeout=3) or [])
            self.root.after(0, lambda: self.update_speaker_list(found))

        threading.Thread(target=scan, daemon=True).start()

    def update_speaker_list(self, found):
        self.refresh_btn.config(state=tk.NORMAL)
        self.speakers = {f"{s.player_name} ({s.ip_address})": s for s in found}
        names = list(self.speakers.keys())

        if names:
            self.speaker_combo["values"] = names
            saved_spk = self.cfg.get("selected_speaker", "")
            idx = names.index(saved_spk) if saved_spk in names else 0
            self.speaker_combo.current(idx)
            self.on_speaker_selected(save=False)
            log_msg(f"Ready — Found {len(names)} speaker(s).")

            if not self.initial_resume_done:
                self.initial_resume_done = True
                if self.cfg.get("was_streaming", False):
                    log_msg("Resuming previous active stream...")
                    self.root.after(200, self.start_stream)
        else:
            self.speaker_combo["values"] = []
            self.speaker_var.set("")
            log_msg("No Sonos speakers found.")

    def on_speaker_selected(self, event=None, save=True):
        speaker = self.speakers.get(self.speaker_var.get())
        if speaker:
            self.active_speaker = speaker
            try:
                vol = speaker.volume
                self.vol_var.set(vol)
                self.vol_label.config(text=f"{vol}%")
            except Exception:
                pass
            if save:
                self.save_current_settings()

    def on_volume_change(self, val):
        vol = int(float(val))
        self.vol_label.config(text=f"{vol}%")
        if self.active_speaker:
            threading.Thread(target=lambda: setattr(self.active_speaker, "volume", vol), daemon=True).start()

    def on_mute_toggle(self):
        self.save_current_settings()
        if STREAMING_ACTIVE.is_set():
            threading.Thread(target=set_physical_speakers_mute, args=(self.mute_pc_var.get(),), daemon=True).start()

    def start_stream(self):
        if not self.active_speaker:
            messagebox.showwarning("No Speaker", "Please select a Sonos speaker first.")
            return
        if SELECTED_DEVICE_INDEX is None:
            messagebox.showwarning("No Audio Source", "Please select a PC audio source.")
            return

        self.start_btn.config(state=tk.DISABLED)
        self.stop_btn.config(state=tk.NORMAL)
        self._update_tray_state(True)
        self.save_current_settings(streaming_state=True)

        def startup_sequence():
            try:
                fx_running = is_fxsound_running()
                if not fx_running:
                    ensure_windows_default_when_fxsound_off()
                    if "16ch" in SELECTED_DEVICE_NAME.lower() or "fxsound" in SELECTED_DEVICE_NAME.lower():
                        self.root.after(0, self.load_audio_devices)
                        time.sleep(0.25)

                if self.auto_fx_var.get() and fx_running and "16ch" in SELECTED_DEVICE_NAME.lower():

                    FX_AUTO.switch_to_cable()
                    time.sleep(0.5)

                STREAMING_ACTIVE.set()
                BROADCASTER.start()
                self.start_windows_volume_sync()

                if self.mute_pc_var.get():
                    set_physical_speakers_mute(True)

                local_ip = get_local_ip()
                stream_url = f"http://{local_ip}:{PORT}/stream.wav"
                log_msg(f"Sending WAV URL: {stream_url}")
                self.active_speaker.play_uri(stream_url, title="Windows PC Audio")
            except Exception as e:
                self.root.after(0, lambda: self.handle_stream_error(str(e)))

        threading.Thread(target=startup_sequence, daemon=True).start()

    def handle_stream_error(self, err):
        self.stop_stream()
        messagebox.showerror("Stream Error", f"Could not start stream on Sonos:\n{err}")

    def stop_stream(self):
        STREAMING_ACTIVE.clear()
        self.start_btn.config(state=tk.NORMAL)
        self.stop_btn.config(state=tk.DISABLED)
        self._update_tray_state(False)
        self.save_current_settings(streaming_state=False)

        def shutdown_sequence():
            if self.active_speaker:
                try:
                    self.active_speaker.stop()
                except Exception:
                    pass
            BROADCASTER.stop_and_wait()
            if self.auto_fx_var.get():
                FX_AUTO.restore()
            set_physical_speakers_mute(False)
            log_msg("Stopped.")

        threading.Thread(target=shutdown_sequence, daemon=True).start()

    def exit_application(self):
        """Fully shuts down streaming, restores FxSound & speakers, removes tray icon, and closes the app."""
        self.save_current_settings(streaming_state=self.is_streaming_ui)
        STREAMING_ACTIVE.clear()
        if self.active_speaker:
            try:
                self.active_speaker.stop()
            except Exception:
                pass
        BROADCASTER.stop_and_wait()
        if self.auto_fx_var.get():
            FX_AUTO.restore()
        set_physical_speakers_mute(False)
        if self.tray_icon:
            try:
                self.tray_icon.stop()
            except Exception:
                pass
        if self.server:
            self.server.shutdown()
        self.root.destroy()

WAKE_PORT = 8001
MUTEX_HANDLE = None

def ensure_single_instance() -> bool:
    """Prevents multiple instances; signals the active instance to show its window and exits."""
    global MUTEX_HANDLE
    MUTEX_HANDLE = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\PCToSonosStreamer_SingleInstance_Mutex")
    if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        try:
            with socket.create_connection(("127.0.0.1", WAKE_PORT), timeout=0.5) as s:
                s.sendall(b"SHOW")
        except Exception:
            pass
        return False
    return True

if __name__ == "__main__":
    if not ensure_single_instance():
        sys.exit(0)
    root = tk.Tk()
    app = SonosStreamerApp(root)
    root.mainloop()