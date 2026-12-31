"""DuoSpeaker: play the laptop's audio on the laptop AND a phone, in sync.

apps -> virtual speaker -> loopback capture -> numbered samples
                                                |-> laptop speakers at T + delay
                                                '-> phone           at T + delay
Both ends compute "which sample should be audible right now" from one clock
(this process's perf_counter) and nudge their playback rate to stay on it.
"""
import argparse, asyncio, ctypes, hashlib, hmac, io, json, re, secrets, socket, struct, sys, threading, time, winreg
from pathlib import Path

import comtypes
import comtypes.client
import numpy as np
import pyaudiowpatch as pa
import qrcode
import qrcode.image.svg
from aiohttp import WSMsgType, web
from pycaw.pycaw import AudioUtilities, ERole

import rawmic
from desktop import ICON, Tray, brand_shortcut, open_window
from nowplaying import NowPlaying

SR = 48000
CHUNK = 480
RING = SR * 8
HERE = Path(__file__).parent
STATE = HERE / "state.json"
APK = HERE / "DuoSpeaker.apk"
SINK_NAME = "Virtual Speakers for AudioRelay"
now = time.perf_counter
WINDOWLESS = sys.stdout is None  # started with pythonw


def load_state():
    try:
        return json.loads(STATE.read_text())
    except (OSError, ValueError):
        return {}


def save_state(**kw):
    STATE.write_text(json.dumps({**load_state(), **kw}, indent=1))


class Ring:
    """Stereo float ring addressed by absolute sample number."""

    def __init__(self):
        self.buf = np.zeros((RING, 2), np.float32)
        self.head = 0

    def write(self, idx, x):
        if idx > self.head:  # gap in capture: make sure stale audio is not replayed
            n = min(idx - self.head, RING)
            self.buf[np.arange(idx - n, idx) % RING] = 0
        self.buf[np.arange(idx, idx + len(x)) % RING] = x
        self.head = idx + len(x)

    def read(self, pos):
        i = np.floor(pos).astype(np.int64)
        f = (pos - i)[:, None].astype(np.float32)
        out = self.buf[i % RING] * (1 - f) + self.buf[(i + 1) % RING] * f
        bad = (i + 1 >= self.head) | (i < self.head - RING + SR) | (i < 0)
        out[bad] = 0
        return out, int((i + 1 >= self.head).sum())


PLACES = ("together", "left", "right", "behind", "front")
THEME = ("accent", "on", "tonal", "card", "text", "dim", "third", "onthird")
REAR_DELAY = int(SR * 0.015)  # late enough that the front speaker "wins", too short to be an echo


def soft_limit(x):
    a = np.abs(x)
    return np.where(a > 0.8, np.sign(x) * (0.8 + 0.2 * np.tanh((a - 0.8) / 0.2)), x).astype(np.float32)


def spatial_mix(x, late, place, w):
    """Split stereo `x` into (laptop, phone) feeds for where the phone is standing.
    `late` is the same audio REAR_DELAY samples earlier; w = 0..1 effect strength."""
    if place == "together":
        return x, x
    if place in ("left", "right"):  # each device becomes one side of a wide stereo pair
        near, far = (1 + w) / 2, (1 - w) / 2
        left = np.repeat(x[:, :1] * near + x[:, 1:] * far, 2, axis=1)
        right = np.repeat(x[:, 1:] * near + x[:, :1] * far, 2, axis=1)
        return (right, left) if place == "left" else (left, right)
    # Rear feed: fade out what both channels share (voice, bass), keep what differs (ambience).
    side = late - late[:, ::-1]
    rear = soft_limit(late * (1 - w) + side * 0.9 * w)
    return (x, rear) if place == "behind" else (rear, x)


# Settings shared by every open page: name -> (lowest, highest, default)
LIMITS = {"width": (0, 1, 0.6), "delay": (80, 1500, 400), "trim": (-300, 300, 0),
          "laptop": (0, 1, 1), "phone": (0, 1, 1)}


def feeds(x, late, mix):
    place, w, laptop, phone = mix
    a, b = spatial_mix(x, late, place, w)
    return a * np.float32(laptop), b * np.float32(phone)


def chirp():
    n = int(SR * 0.06)
    t = np.arange(n) / SR
    return (np.sin(2 * np.pi * (1500 * t + (6000 - 1500) / (2 * 0.06) * t * t)) * np.hanning(n)).astype(np.float32)


def analyse(x, first):
    """x: recording. first: seconds into it when the laptop's first beep is due.
    Laptop beeps are due every second from there, phone beeps half a second after each."""
    c = chirp()
    size = 1 << int(np.ceil(np.log2(len(x) + len(c))))
    f = np.fft.fft(x, size) * np.conj(np.fft.fft(c, size))
    f[size // 2:] = 0  # analytic signal -> smooth envelope
    env = np.abs(np.fft.ifft(f))[: len(x)]
    floor = np.median(env) + 1e-9
    heard = {}
    for k in range(8):
        a = max(0, int((first + k / 2 - 0.2) * SR))
        win = env[a:a + int(0.45 * SR)]
        if len(win) and win.max() > 25 * floor:
            heard[k] = a + int(win.argmax())
    laptop, phone = sum(k % 2 == 0 for k in heard), sum(k % 2 for k in heard)
    print(f"Beep test: heard laptop {laptop}/4, phone {phone}/4")
    if laptop < 3 and phone < 3:
        return {"error": "The laptop microphone could not hear either device. Turn both up and retry."}
    if laptop < 3 or phone < 3:
        good, bad, n = ("phone", "laptop", laptop) if laptop < 3 else ("laptop", "phone", phone)
        return {"error": f"Heard the {good}, but only {n} of 4 beeps from the {bad}. Turn the {bad} up and retry."}
    late = [(heard[k + 1] - heard[k]) / SR * 1000 - 500 for k in (0, 2, 4, 6) if k in heard and k + 1 in heard]
    if len(late) < 2 or max(late) - min(late) > 25:
        return {"error": "The beeps were too uneven to measure. Retry somewhere quieter."}
    return {"late_ms": round(float(np.median(late)), 1), "spread_ms": round(float(max(late) - min(late)), 1)}


def pick_microphone():
    """The laptop's own mic. Virtual mics (e.g. NVIDIA Broadcast) filter beeps out as noise."""
    mics = [d for d in AudioUtilities.GetAllDevices()
            if d.id.startswith("{0.0.1.") and "Active" in str(d.state) and "NVIDIA" not in (d.FriendlyName or "")]
    return next((d for d in mics if "Realtek" in d.FriendlyName), mics[0] if mics else None)


class Engine:
    def __init__(self, args):
        self.delay = args.delay / 1000
        self.mix = (args.place, args.width, args.laptop, args.phone)
        self._mix = self.mix
        self._hist = np.zeros((REAR_DELAY, 2), np.float32)
        self.p = pa.PyAudio()
        api = self.p.get_host_api_info_by_type(pa.paWASAPI)
        devs = [self.p.get_device_info_by_index(i) for i in range(self.p.get_device_count())]
        devs = [d for d in devs if d["hostApi"] == api["index"]]
        outs = [d for d in devs if d["maxOutputChannels"]]

        def pick(items, name, what):
            for d in items:
                if name.lower() in d["name"].lower():
                    return d
            sys.exit(f"No {what} matching '{name}'. Available: " + ", ".join(d["name"] for d in items))

        self.sink = pick(outs, args.sink, "virtual speaker")
        self.spk = pick(outs, args.speaker, "laptop speaker")
        if self.sink["index"] == self.spk["index"]:
            sys.exit("The virtual speaker and the real speaker must be different devices.")
        loops = [d for d in devs if d.get("isLoopbackDevice")]
        self.loop_dev = pick(loops, self.sink["name"], "loopback")
        self.spk_loop = pick(loops, self.spk["name"], "loopback")
        self.ring = Ring()
        self.idx = 0
        self.epoch = None  # server time at which sample 0 was captured
        self.count = 0
        self.last_cap = 0.0
        self.gain = 1.0
        self.muted = False  # real speakers muted in Windows
        self.volume, self.want_volume = 1.0, None  # Windows volume 0..1, and a requested change
        self.on_volume = lambda: None
        self._g = 1.0
        self.probe = None  # first sample of a running calibration
        self.chirp = chirp()
        self.rp = None
        self.err = 0.0
        self.jumps = self.underruns = 0
        self.on_chunk = lambda *_: None
        self.streams = []

    def start(self):
        o = self.p.open
        # Loopback goes quiet when nothing plays; a silent stream keeps its clock running.
        self.streams.append(o(format=pa.paInt16, channels=2, rate=SR, output=True,
                              output_device_index=self.sink["index"], frames_per_buffer=CHUNK,
                              stream_callback=lambda _, n, t, s: (bytes(n * 4), pa.paContinue)))
        self.streams.append(o(format=pa.paInt16, channels=2, rate=SR, input=True,
                              input_device_index=self.loop_dev["index"], frames_per_buffer=CHUNK,
                              stream_callback=self._capture))
        self.streams.append(o(format=pa.paFloat32, channels=2, rate=SR, output=True,
                              output_device_index=self.spk["index"], frames_per_buffer=CHUNK,
                              stream_callback=self._play))
        self.out = self.streams[-1]

    def stop(self):
        for s in self.streams:
            try:
                s.close()
            except OSError:
                pass
        self.p.terminate()

    def _capture(self, data, n, _t, _s):
        t = now()
        x = np.frombuffer(data, np.int16).reshape(-1, 2).astype(np.float32) / 32768
        inst = t - (self.idx + n) / SR
        if self.epoch is None:
            self.epoch = inst
        elif inst - self.epoch > 0.12:  # capture stalled: skip numbering forward
            self.idx += int((inst - self.epoch) * SR)
        else:
            self.count += 1
            self.epoch += (inst - self.epoch) * max(0.002, 1 / (self.count + 1))
        g = self.gain
        x = x * np.linspace(self._g, g, n, dtype=np.float32)[:, None]
        self._g = g
        joined = np.concatenate([self._hist, x])
        late, self._hist = joined[:n], joined[n:]
        mix = self.mix
        local, phone = feeds(x, late, mix)
        if mix != self._mix:  # crossfade so changing placement does not click
            f = np.linspace(0, 1, n, dtype=np.float32)[:, None]
            a, b = feeds(x, late, self._mix)
            local, phone = a * (1 - f) + local * f, b * (1 - f) + phone * f
            self._mix = mix
        if self.probe is not None:
            local, phone = self._probe(n, 0), self._probe(n, SR // 2)
        self.ring.write(self.idx, local)
        self.on_chunk(self.idx, self.epoch, phone)
        self.idx += n
        self.last_cap = t
        return None, pa.paContinue

    def _probe(self, n, shift, beeps=4):
        y = np.zeros((n, 2), np.float32)
        r = np.arange(self.idx, self.idx + n) - self.probe - shift
        k, m = r // SR, r % SR
        ok = (r >= 0) & (k < beeps) & (m < len(self.chirp))
        y[ok] = 0.35 * self.chirp[m[ok]][:, None]
        return y

    def _play(self, _in, n, info, _s):
        if self.epoch is None:
            return bytes(n * 8), pa.paContinue
        lat = info["output_buffer_dac_time"] - info["current_time"]
        if not 0 <= lat < 0.5:
            lat = 0.03
        target = (now() + lat - self.delay - self.epoch) * SR
        if self.rp is None:
            self.rp = target
        err = target - self.rp
        self.err += (err - self.err) * 0.05
        if abs(err) > 0.06 * SR:
            self.rp, self.err = target, 0.0
            self.jumps += 1
        rate = 1 + max(-0.004, min(0.004, self.err / SR / 1.5))
        pos = self.rp + np.arange(n) * rate
        self.rp += n * rate
        out, missing = self.ring.read(pos)
        self.underruns += missing > 0
        return out.astype(np.float32).tobytes(), pa.paContinue

    def calibrate(self, use_loopback=False):
        """Beep from each device in turn, record, return how late the phone is (ms)."""
        comtypes.CoInitialize()  # runs on a worker thread; WASAPI needs COM there
        done, res = threading.Event(), {}

        def listen():
            comtypes.CoInitialize()
            try:
                mic = pick_microphone()
                if mic is None:
                    raise OSError("no laptop microphone found")
                res["x"] = rawmic.record(mic._dev, done.is_set)
            except OSError as e:
                res["error"] = e
            res["end"] = now()

        t = threading.Thread(target=self._listen_loopback if use_loopback else listen,
                             args=(done, res) if use_loopback else (), daemon=True)
        t.start()
        try:
            time.sleep(0.3)
            begin = self.idx + SR // 5
            due = self.epoch + begin / SR + self.delay
            self.probe = begin
            time.sleep(4.4 + self.delay + 0.4)
        finally:
            self.probe = None
            done.set()
            t.join(3)
        if "error" in res or not len(res.get("x", ())):
            raise OSError(res.get("error", "the microphone returned no audio"))
        x = res["x"]
        return analyse(x, due - (res["end"] - len(x) / SR))

    def _listen_loopback(self, done, res):  # test aid: "hear" the speaker feed digitally
        comtypes.CoInitialize()
        rec = []
        s = self.p.open(format=pa.paInt16, channels=2, rate=SR, input=True, frames_per_buffer=CHUNK,
                        input_device_index=self.spk_loop["index"],
                        stream_callback=lambda b, n, t, st: (rec.append(b), (None, pa.paContinue))[1])
        done.wait()
        s.close()
        res["x"], res["end"] = np.frombuffer(b"".join(rec), np.int16)[::2] / 32768, now()


class Finder(asyncio.DatagramProtocol):
    """Lets a paired phone find this laptop after its address changes, without revealing the key."""

    def __init__(self, token):
        self.token = token.encode()

    def connection_made(self, transport):
        self.transport = transport

    def datagram_received(self, data, addr):
        if len(data) == 20 and data[:4] == b"DUO?":
            self.transport.sendto(hmac.digest(self.token, data[4:], hashlib.sha256), addr)


class Server:
    def __init__(self, eng, token, args):
        self.eng, self.token, self.args = eng, token, args
        self.clients = {}  # phones: socket -> audio queue
        self.phones = {}  # phone socket -> address
        self.remotes = set()  # control pages on the laptop
        self.busy = False
        self.status = ""
        st = load_state()
        self.kind = st.get("kind", "web")  # browser and app have different delays, so each keeps its own trim
        self.trims = st.get("trims", {})
        self.apps = {}  # socket -> address of phones using the app
        self.stats = {}
        self.media = NowPlaying(self.media_changed)
        # trim stays None until a phone reports the value it saved in an older version
        self.set = {k: getattr(args, k) for k in ("place", *LIMITS)}
        self.set["theme"] = load_state().get("theme", {})

    def state(self):
        return {"t": "state", **self.set, "trim": self.set["trim"] or 0, "phones": len(self.clients),
                "status": self.status if self.clients else "", "busy": self.busy, "on": True, "muted": self.eng.muted, "stats": self.stats,
                "volume": self.eng.volume}

    async def tell(self, msg, only=None):
        for c in list(only if only is not None else [*self.clients, *self.remotes]):
            try:
                await c.send_json(msg)
            except (ConnectionError, RuntimeError):
                pass

    async def change(self, d):
        for k, v in d.items():
            if k == "volume":  # the Windows volume, applied by follow_volume
                self.eng.volume = self.eng.want_volume = max(0.0, min(1.0, float(v)))
            elif k == "theme" and isinstance(v, dict):  # the phone's Material You colours
                self.set[k] = {n: c for n, c in v.items() if n in THEME and re.fullmatch("#[0-9a-f]{6}", str(c))}
            elif k == "place" and v in PLACES:
                self.set[k] = v
            elif k in LIMITS:
                lo, hi, _ = LIMITS[k]
                self.set[k] = max(lo, min(hi, float(v)))
        self.eng.delay = self.set["delay"] / 1000
        self.eng.mix = tuple(self.set[k] for k in ("place", "width", "laptop", "phone"))
        save_state(**self.set)
        await self.tell(self.state())

    async def power(self, on):
        """Off ends this whole process; the control page starts it again with a duospeaker: link."""
        if not on and not self.busy:
            await self.tell({"t": "off"})
            await asyncio.sleep(0.2)
            self.quit.set()

    async def hello(self, ws, addr, d):
        kind = "app" if d.get("kind") == "app" else "web"
        if kind == "app":
            self.apps[ws] = addr
            for c, a in list(self.phones.items()):  # same phone also has the web page playing
                if a == addr and c is not ws and c not in self.apps:
                    await self.tell({"t": "replaced"}, [c])
                    asyncio.create_task(c.close())
        if kind != self.kind:
            self.trims[self.kind], self.kind = self.set["trim"] or 0, kind
            save_state(kind=kind, trims=self.trims)
            await self.change({"trim": self.trims.get(kind, 0)})
        elif self.set["trim"] is None:
            await self.change({"trim": d.get("trim", 0)})

    def media_changed(self, info):  # now-playing thread
        self.loop.call_soon_threadsafe(
            lambda: asyncio.ensure_future(self.tell({"t": "media", "now": info})))

    async def art(self, req):
        art = self.media.art
        if not self.ok(req):
            return web.Response(status=403)
        if not art:
            return web.Response(status=404)
        return web.Response(body=art[1], content_type=art[0] or "application/octet-stream")

    async def apk(self, req):
        if not self.ok(req):
            return web.Response(status=403)
        if not APK.exists():
            return web.Response(status=404, text="The Android app has not been built yet.")
        return web.FileResponse(APK, headers={"Content-Type": "application/vnd.android.package-archive",
                                              "Content-Disposition": 'attachment; filename="DuoSpeaker.apk"'})

    async def calibrate(self):
        if self.busy:
            return
        if not self.clients:
            return await self.tell({"t": "cal", "error": "No phone is connected."})
        self.busy = True
        await self.tell(self.state())
        try:
            r = await asyncio.to_thread(self.eng.calibrate, self.args.cal_loopback)
        except OSError as e:
            r = {"error": f"Could not open the microphone: {e}"}
        finally:
            self.busy = False
        await self.change({"trim": (self.set["trim"] or 0) + r.get("late_ms", 0)})
        await self.tell({"t": "cal", **r})

    async def qr(self, req):
        if not self.ok(req):
            return web.Response(status=403)
        buf = io.BytesIO()
        url = f"http://{lan_ip()}:{self.port}/?k={self.token}"
        qrcode.make(url, image_factory=qrcode.image.svg.SvgPathFillImage, border=3).save(buf)
        return web.Response(body=buf.getvalue(), content_type="image/svg+xml")

    def ok(self, req):
        return hmac.compare_digest(req.query.get("k", "").encode(), self.token.encode())

    async def page(self, req):
        if not self.ok(req):
            return web.Response(status=403, text="Scan the QR code shown on the laptop.")
        return web.FileResponse(HERE / "phone.html", headers={"Cache-Control": "no-store"})

    async def keepawake(self, _req):
        return web.FileResponse(HERE / "keepawake.mp4")

    def push(self, idx, epoch, x):  # audio thread
        if self.clients:
            pcm = (np.clip(x, -1, 1) * 32767).astype("<i2").tobytes()
            msg = struct.pack("<ddd", idx, epoch, self.eng.delay) + pcm
            self.loop.call_soon_threadsafe(self.fan, msg)

    def fan(self, msg):
        for q in self.clients.values():
            if q.full():  # phone stalled: drop oldest, numbering keeps it aligned
                q.get_nowait()
            q.put_nowait(msg)

    async def ws(self, req):
        if not self.ok(req):
            return web.Response(status=403)
        remote = "pc" in req.query  # a control page: no audio
        if not remote and req.remote == req.transport.get_extra_info("sockname")[0] and not self.args.no_switch:
            # Playing on the laptop itself would be captured again: endless echo.
            return web.Response(status=409)
        if not remote and "Mozilla" in req.headers.get("User-Agent", "") and req.remote in self.apps.values():
            return web.Response(status=409)  # this phone already plays through the app
        ws = web.WebSocketResponse(heartbeat=10, compress=False)
        await ws.prepare(req)
        task = None
        if remote:
            self.remotes.add(ws)
        else:
            q = self.clients[ws] = asyncio.Queue(60)
            self.phones[ws] = req.remote
            print(f"Phone connected ({req.remote})")

            # Bad WiFi: keep little in the pipe and never send sound that would arrive too late to play,
            # so the phone is back in sync as soon as the connection is.
            req.transport.get_extra_info("socket").setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 65536)
            req.transport.set_write_buffer_limits(high=8192)

            async def pump():
                while True:
                    msg = await q.get()
                    idx, epoch, delay = struct.unpack_from("<ddd", msg)
                    if now() - (epoch + idx / SR) < delay - 0.08:
                        await ws.send_bytes(msg)

            task = asyncio.create_task(pump())
        await self.tell(self.state())
        await self.tell({"t": "media", "now": self.media.current()}, [ws])
        try:
            async for m in ws:
                if m.type != WSMsgType.TEXT:
                    continue
                d = json.loads(m.data)
                if d["t"] == "ping":
                    await ws.send_json({"t": "pong", "c": d["c"], "s": now() * 1000})
                elif d["t"] == "hello" and not remote:
                    await self.hello(ws, req.remote, d)
                elif d["t"] == "set":
                    await self.change(d["v"])
                elif d["t"] == "power":
                    await self.power(bool(d["on"]))
                elif d["t"] == "status" and not remote:
                    self.status = str(d["text"])[:200]
                    self.stats = d.get("stats", {})
                    if "arriving late" in self.status and self.stats.get("rtt", 0) > 40:
                        self.status = "The phone's WiFi is weak. Use 5 GHz or move closer to the router."
                    await self.tell(self.state())
                elif d["t"] == "media":
                    self.media.command(d["cmd"], float(d.get("pos", 0)))
                elif d["t"] == "cal":
                    self.cal_task = asyncio.create_task(self.calibrate())
        except (ConnectionError, ValueError, KeyError, TypeError, AttributeError):
            pass
        finally:
            if task:
                task.cancel()
                print("Phone disconnected")
            for table in (self.clients, self.phones, self.apps):
                table.pop(ws, None)
            self.remotes.discard(ws)
            await self.tell(self.state())
        return ws

    async def run(self, port):
        self.loop, self.port, self.quit = asyncio.get_running_loop(), port, asyncio.Event()
        app = web.Application()
        app.add_routes([web.get("/", self.page), web.get("/ws", self.ws), web.get("/qr.svg", self.qr), web.get("/app.apk", self.apk), web.get("/art", self.art), web.get("/keepawake.mp4", self.keepawake)])
        runner = web.AppRunner(app, access_log=None, shutdown_timeout=1)
        await runner.setup()
        await web.TCPSite(runner, "0.0.0.0", port).start()
        try:
            await self.loop.create_datagram_endpoint(lambda: Finder(self.token), local_addr=("0.0.0.0", port))
        except OSError as e:
            print(f"Phones will not find this laptop by themselves if its address changes ({e}).")
        self.eng.on_chunk = self.push
        self.eng.on_volume = lambda: self.loop.call_soon_threadsafe(
            lambda: asyncio.ensure_future(self.tell(self.state())))
        self.media.start()
        if self.args.open:
            open_window(control_url(port, self.token))
        tray = Tray(lambda: open_window(control_url(port, self.token)),
                    lambda: self.loop.call_soon_threadsafe(lambda: asyncio.ensure_future(self.power(False))))
        tray.start()
        try:
            while not self.quit.is_set():
                try:
                    await asyncio.wait_for(self.quit.wait(), 5)
                    break
                except asyncio.TimeoutError:
                    pass
                if now() - self.eng.last_cap > 3:
                    print("Warning: no audio is arriving from the virtual speaker. Restart DuoSpeaker.")
                if self.args.stats:
                    e = self.eng
                    print(f"laptop err {e.err / SR * 1000:+.2f} ms, jumps {e.jumps}, underruns {e.underruns}")
        finally:
            tray.stop()
            await runner.cleanup()


def endpoint(name):
    for d in AudioUtilities.GetAllDevices():
        if d.FriendlyName and d.id.startswith("{0.0.0.") and name.lower() in d.FriendlyName.lower() \
                and "Active" in str(d.state):
            return d
    return None


def follow_volume(eng, dev_id, speaker_id):
    """Loopback ignores the volume keys, so read the virtual speaker's volume and apply it."""
    comtypes.CoInitialize()
    devs = {d.id: d for d in AudioUtilities.GetAllDevices()}
    v, real = devs[dev_id].EndpointVolume, devs[speaker_id].EndpointVolume
    while True:
        try:
            eng.muted = bool(real.GetMute())
            want, eng.want_volume = eng.want_volume, None
            if want is not None:
                v.SetMasterVolumeLevelScalar(want, None)
                v.SetMute(0, None)
            silent = v.GetMute()
            eng.gain = 0.0 if silent else 10 ** (v.GetMasterVolumeLevel() / 20)
            level = 0.0 if silent else round(v.GetMasterVolumeLevelScalar(), 2)
            if eng.want_volume is None and level != round(eng.volume, 2):  # volume keys were used
                eng.volume = level
                eng.on_volume()
        except comtypes.COMError:
            pass
        time.sleep(0.08)


def set_default(dev_id):
    AudioUtilities.SetDefaultDevice(dev_id, [ERole.eConsole, ERole.eMultimedia])


def take_over(speaker_name, sink_name):
    """Make the virtual speaker the Windows output, remembering what to go back to."""
    sink, cur = endpoint(sink_name).id, AudioUtilities.GetSpeakers().id
    if cur == sink:  # left over from a crash
        cur = load_state().get("restore") or endpoint(speaker_name).id
    save_state(restore=cur)
    set_default(sink)
    # From here the mute key only reaches the virtual speaker, so a muted real one would be stuck.
    endpoint(speaker_name).EndpointVolume.SetMute(0, None)
    print("Windows sound output is now routed through DuoSpeaker.")


def restore_default():
    old = load_state().get("restore")
    if old:
        set_default(old)
        save_state(restore=None)
        print("Windows sound output is back on your normal speakers.")


def control_url(port, token):
    return f"http://localhost:{port}/?k={token}&pc"  # localhost lets the browser remember "always open"


def register():
    """Per-user: a duospeaker: link that starts this app, and a Start menu shortcut."""
    exe, script = str(HERE / ".venv" / "Scripts" / "pythonw.exe"), str(HERE / "duo.py")
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, r"Software\Classes\duospeaker") as k:
        winreg.SetValueEx(k, "", 0, winreg.REG_SZ, "URL:DuoSpeaker")
        winreg.SetValueEx(k, "URL Protocol", 0, winreg.REG_SZ, "")
        # The link's text is deliberately not passed on: a web page can only start the app, nothing else.
        with winreg.CreateKey(k, r"shell\open\command") as c:
            winreg.SetValueEx(c, "", 0, winreg.REG_SZ, f'"{exe}" "{script}" --no-open')
    shell = comtypes.client.CreateObject("WScript.Shell", dynamic=True)
    path = Path(shell.SpecialFolders("Programs")) / "DuoSpeaker.lnk"
    link = shell.CreateShortcut(str(path))
    link.TargetPath, link.Arguments, link.WorkingDirectory = exe, f'"{script}"', str(HERE)
    link.IconLocation = f"{ICON},0"
    link.Description = "Play this laptop's sound on your phone too"
    link.Save()
    brand_shortcut(path)


def unregister():
    for sub in (r"\shell\open\command", r"\shell\open", r"\shell", ""):
        try:
            winreg.DeleteKey(winreg.HKEY_CURRENT_USER, r"Software\Classes\duospeaker" + sub)
        except FileNotFoundError:
            pass
    shell = comtypes.client.CreateObject("WScript.Shell", dynamic=True)
    (Path(shell.SpecialFolders("Programs")) / "DuoSpeaker.lnk").unlink(missing_ok=True)
    print("Removed the Start menu shortcut and the duospeaker: link.")


def lan_ip():
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("192.0.2.1", 9))  # sends nothing; just asks which interface would be used
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"  # not on a network yet
    finally:
        s.close()


def port_taken(port):
    with socket.socket() as s:
        try:
            s.bind(("0.0.0.0", port))
        except OSError:
            return True
    return False


def main():
    st = load_state()
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=8765)
    for k, (lo, hi, default) in LIMITS.items():
        ap.add_argument(f"--{k}", type=float, default=st.get(k, None if k == "trim" else default),
                        help=f"{lo} to {hi}")
    ap.add_argument("--no-open", dest="open", action="store_false", help="don't open the control page")
    ap.add_argument("--place", choices=PLACES, default=st.get("place", "together"), help="where the phone is")
    ap.add_argument("--sink", default=SINK_NAME)
    ap.add_argument("--speaker", default="Speakers (Realtek")
    ap.add_argument("--no-switch", action="store_true", help="don't change the Windows default output")
    ap.add_argument("--restore", action="store_true", help="put the default output back and exit")
    ap.add_argument("--unregister", action="store_true", help="remove the Start menu shortcut and link, then exit")
    ap.add_argument("--stats", action="store_true")
    ap.add_argument("--cal-loopback", action="store_true", help=argparse.SUPPRESS)
    args = ap.parse_args()
    token = st.get("token") or secrets.token_urlsafe(9)
    kernel = ctypes.WinDLL("kernel32")
    kernel.CreateMutexW.restype = ctypes.c_void_p
    only = ctypes.c_void_p(kernel.CreateMutexW(None, False, "DuoSpeakerRunning"))  # held until this process ends
    for _ in range(60):
        if port_taken(args.port):
            if args.open and not (args.restore or args.unregister):
                open_window(control_url(args.port, token))
            sys.exit(0 if WINDOWLESS else "DuoSpeaker is already running (or its port is taken).")
        # A copy that was just turned off may still be putting the speakers back: let it finish first.
        if kernel.WaitForSingleObject(only, 250) != 0x102:
            break
    else:
        sys.exit("Another copy of DuoSpeaker is stuck. End pythonw in Task Manager and try again.")
    if WINDOWLESS:
        sys.stdout = sys.stderr = open(HERE / "duo.log", "w", encoding="utf-8", buffering=1)
    else:
        sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
    if args.restore:
        return restore_default()
    if args.unregister:
        return unregister()
    try:
        register()
    except (OSError, comtypes.COMError) as e:
        print(f"Could not add the Start menu shortcut: {e}")
    save_state(token=token)
    eng = Engine(args)
    sink = endpoint(args.sink)
    if sink is None or endpoint(args.speaker) is None:
        sys.exit(f"Windows has no active output called '{args.sink if sink is None else args.speaker}'.")
    threading.Thread(target=follow_volume, args=(eng, sink.id, endpoint(args.speaker).id), daemon=True).start()
    eng.start()

    def on_close(_event):  # console window closed / logoff
        comtypes.CoInitialize()
        restore_default()
        return False

    handler = ctypes.WINFUNCTYPE(ctypes.c_int, ctypes.c_uint)(lambda e: on_close(e) if e >= 2 else False)
    ctypes.windll.kernel32.SetConsoleCtrlHandler(handler, True)
    try:
        if not args.no_switch:
            take_over(args.speaker, args.sink)
        url = f"http://{lan_ip()}:{args.port}/?k={token}"
        qr = qrcode.QRCode(border=2)  # shown in a console only
        qr.add_data(url)
        if not WINDOWLESS:
            qr.print_ascii(invert=True)
        print(f"Scan with your phone (same WiFi), or open:\n  {url}\n\n"
              f"Laptop controls:\n  {control_url(args.port, token)}\n\nPress Ctrl+C to stop.\n")
        asyncio.run(Server(eng, token, args).run(args.port))
    except KeyboardInterrupt:
        pass
    finally:
        restore_default()
        eng.stop()


if __name__ == "__main__":
    try:
        main()
    except (Exception, SystemExit) as e:
        if WINDOWLESS and getattr(e, "code", e) not in (0, None):
            ctypes.windll.user32.MessageBoxW(None, str(e), "DuoSpeaker could not start", 0x10)
        raise
