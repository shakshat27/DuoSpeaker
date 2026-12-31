"""What this laptop is playing (as Windows' own media controls see it), and controls for it."""
import asyncio, hashlib, threading, time
from datetime import datetime, timezone

from winrt.windows.media.control import (
    GlobalSystemMediaTransportControlsSessionManager as Manager,
    GlobalSystemMediaTransportControlsSessionPlaybackStatus as Status)
from winrt.windows.storage.streams import Buffer, InputStreamOptions


class NowPlaying(threading.Thread):
    """Calls on_change(info or None) from its own thread; `art` holds (type, bytes, id) of the cover."""

    def __init__(self, on_change):
        super().__init__(daemon=True, name="nowplaying")
        self.on_change = on_change
        self.info, self.sent_at, self.art = None, 0.0, None
        self.loop = self.session = None

    def run(self):
        try:
            asyncio.run(self._watch())
        except Exception as e:  # music must keep playing even if this extra fails
            print(f"Now-playing info is unavailable: {e!r}")

    async def _watch(self):
        self.loop, self.wake = asyncio.get_running_loop(), asyncio.Event()
        manager = await Manager.request_async()
        poke = lambda *_: self.loop.call_soon_threadsafe(self.wake.set)
        manager.add_current_session_changed(poke)
        hooked, props, stale = None, None, True

        def changed(*_):
            nonlocal stale
            stale = True
            poke()

        while True:
            self.wake.clear()
            try:
                s = self.session = manager.get_current_session()
                if s is None:
                    hooked = props = None
                    self._publish(None)
                else:
                    if hooked is None or s.source_app_user_model_id != hooked.source_app_user_model_id:
                        hooked, stale = s, True
                        s.add_media_properties_changed(changed)
                        s.add_playback_info_changed(poke)
                        s.add_timeline_properties_changed(poke)
                    if stale or props is None:
                        stale = False
                        props = await s.try_get_media_properties_async()
                        await self._load_art(props.thumbnail)
                    self._publish(self._describe(s, props))
            except OSError:  # the player closed between two calls
                hooked = props = None
            try:
                await asyncio.wait_for(self.wake.wait(), 1)
                await asyncio.sleep(0.05)  # let a burst of changes settle
            except asyncio.TimeoutError:
                pass

    async def _load_art(self, ref):
        self.art = None
        if ref is None:
            return
        try:
            r = await ref.open_read_async()
            if 0 < r.size < 5_000_000:
                b = Buffer(r.size)
                await r.read_async(b, r.size, InputStreamOptions.READ_AHEAD)
                data = bytes(memoryview(b))
                self.art = (r.content_type.split(";")[0], data, hashlib.sha1(data).hexdigest()[:12])
        except OSError:
            pass

    def _describe(self, s, props):
        play, t = s.get_playback_info(), s.get_timeline_properties()
        playing = play.playback_status == Status.PLAYING
        pos, dur = t.position.total_seconds(), t.end_time.total_seconds()
        if playing and dur:
            pos = min(dur, pos + max(0, (datetime.now(timezone.utc) - t.last_updated_time).total_seconds()))
        c = play.controls
        return {"title": props.title, "artist": props.artist, "album": props.album_title, "playing": playing,
                "pos": round(pos, 2), "dur": round(dur, 2), "next": c.is_next_enabled, "prev": c.is_previous_enabled,
                "seek": c.is_playback_position_enabled and dur > 0, "art": self.art[2] if self.art else ""}

    def _publish(self, info):
        old = self.info
        if info and old:
            same = all(info[k] == old[k] for k in info if k != "pos")
            expect = old["pos"] + (time.monotonic() - self.sent_at if old["playing"] else 0)
            if same and abs(info["pos"] - expect) < 1.5:
                return
        elif info is None and old is None:
            return
        self.info, self.sent_at = info, time.monotonic()
        self.on_change(info)

    def current(self):
        """The latest info with its position brought up to date."""
        i = self.info
        if i and i["playing"]:
            i = {**i, "pos": round(i["pos"] + time.monotonic() - self.sent_at, 2)}
        return i

    def command(self, name, pos=0.0):
        if self.loop:
            asyncio.run_coroutine_threadsafe(self._command(name, pos), self.loop)

    async def _command(self, name, pos):
        s = self.session
        if s is None:
            return
        try:
            if name == "seek":
                await s.try_change_playback_position_async(int(max(0.0, pos) * 10_000_000))
            elif name in ("play", "pause", "next", "prev"):
                await {"play": s.try_play_async, "pause": s.try_pause_async, "next": s.try_skip_next_async,
                       "prev": s.try_skip_previous_async}[name]()
        except OSError as e:
            print(f"The player refused '{name}': {e}")
