"""A simulated phone caller on the gateway's Exotel websocket."""

import asyncio
import base64
import json
import time
from collections import deque
from dataclasses import dataclass

import config
import numpy as np
from audio import FRAME_S, RATE, Clips, frames, is_loud, noise_frame
from beats import Interrupt, Murmur, Pause, Say, Scenario, Silence
from ear import Ear, Frame, Utterance
from websockets.asyncio.client import connect
from websockets.exceptions import ConnectionClosed

QUIET_S = 0.7  # the agent has finished
# While it searches, an agent that said "one second" is quiet: a caller waits for the answer.
LOOKUP_QUIET_S = 2.5
THINK_S = 0.3
SILENT_S = 8.0  # the agent says nothing: go on
MAX_CALL_S = 200.0
CLOSED_BY_AGENT = {"agent_ended", "caller_hangup"}


class CallEnded(Exception):
    """The other side closed the call."""


@dataclass
class _Piece:
    pcm: bytes
    voiced: bool
    utterance: Utterance | None = None
    mark: str = ""  # gap_start or part2_start


def quiet_needed(utterances: list[Utterance]) -> float:
    """How much silence shows that the agent has finished answering the last turn."""
    turns = [u for u in utterances if u.kind != "murmur"]  # a murmur asks nothing
    return LOOKUP_QUIET_S if turns and turns[-1].lookup else QUIET_S


def turn_over(ear: Ear, now: float, since: float, quiet_s: float) -> bool:
    """The agent has spoken and stopped, or has said nothing for 8 s after `since`."""
    heard = ear.last_loud_end(now)
    if heard is None or heard <= since:
        return now - since >= SILENT_S
    pending = any(f.loud and f.t > now for f in ear.agent[-20:])
    return now - heard >= quiet_s and not pending


class Phone:
    """Sends one frame every 20 ms whatever happens, and keeps what was heard."""

    def __init__(self, ws, seed: int) -> None:
        self.ws = ws
        self.ear = Ear()
        self.sent: list[Frame] = []
        self.closed = asyncio.Event()
        self.close_reason = ""
        self._queue: deque[_Piece] = deque()
        self._drained = asyncio.Event()
        self._rng = np.random.default_rng(seed)
        self._echoes: set[asyncio.Task] = set()

    async def listen(self) -> None:
        try:
            async for raw in self.ws:
                now = time.perf_counter()
                message = json.loads(raw)
                event = message.get("event")
                if event == "media":
                    self.ear.media(now, base64.b64decode(message["media"]["payload"]))
                elif event == "clear":
                    self.ear.clear(now)
                elif event == "mark":
                    task = asyncio.create_task(self._echo(message["mark"], self.ear.play_end))
                    self._echoes.add(task)
                    task.add_done_callback(self._echoes.discard)
        except ConnectionClosed:
            pass
        finally:
            self.close_reason = self.ws.close_reason or ""
            self.closed.set()

    async def _echo(self, mark: dict, at: float) -> None:
        """Exotel returns a mark once the audio before it has played."""
        cleared = len(self.ear.clears)
        await asyncio.sleep(max(0.0, at - time.perf_counter()))
        if len(self.ear.clears) == cleared and not self.closed.is_set():
            try:
                await self.ws.send(json.dumps({"event": "mark", "mark": mark}))
            except ConnectionClosed:
                pass

    async def send_loop(self) -> None:
        began, index = time.perf_counter(), 0
        while not self.closed.is_set():
            if (wait := began + index * FRAME_S - time.perf_counter()) > 0:
                await asyncio.sleep(wait)
            index += 1
            now = time.perf_counter()
            piece = self._queue.popleft() if self._queue else None
            noise = noise_frame(self._rng)  # drawn every frame, so both arms get the same noise
            pcm = piece.pcm if piece else noise
            voiced = bool(piece and piece.voiced)
            if piece and (said := piece.utterance):
                if not said.start:
                    said.start = now
                if piece.mark == "part2_start":
                    said.part2_start = now
                if voiced:
                    said.end = now + FRAME_S
                if piece.mark == "gap_start":
                    said.gap_start = now + FRAME_S
            payload = base64.b64encode(pcm).decode()
            try:
                await self.ws.send(json.dumps({"event": "media", "media": {"payload": payload}}))
            except ConnectionClosed:
                break
            self.sent.append(Frame(now, pcm, voiced))
            if piece and not self._queue:
                self._drained.set()

    async def play(self, pieces: list[_Piece]) -> None:
        self._drained.clear()
        self._queue.extend(pieces)
        await self._either(self._drained.wait())

    async def _either(self, work) -> None:
        tasks = [asyncio.ensure_future(work), asyncio.ensure_future(self.closed.wait())]
        try:
            await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in tasks:
                task.cancel()
        self.check()

    def check(self) -> None:
        if self.closed.is_set():
            raise CallEnded

    async def sleep(self, seconds: float) -> None:
        await self._either(asyncio.sleep(seconds))

    async def wait_turn(self, since: float, quiet_s: float) -> None:
        while True:
            self.check()
            if turn_over(self.ear, time.perf_counter(), since, quiet_s):
                return
            await asyncio.sleep(FRAME_S)

    async def wait_talking(self, since: float, after_s: float, quiet_s: float) -> bool:
        """True once the agent has been talking for `after_s`; False if it finished first."""
        while True:
            self.check()
            now = time.perf_counter()
            if self.ear.talking_for(now) >= after_s:
                return True
            if turn_over(self.ear, now, since, quiet_s):
                return False
            await asyncio.sleep(FRAME_S)


def _pieces(pcm: bytes, said: Utterance) -> list[_Piece]:
    return [_Piece(f, is_loud(f), said) for f in frames(pcm)]


class Caller:
    def __init__(self, scenario: Scenario, clips: Clips, seed: int) -> None:
        self.scenario, self.clips, self.seed = scenario, clips, seed
        self.utterances: list[Utterance] = []
        self.phone: Phone | None = None
        self.began = self.ended = 0.0

    def _clip(self, text: str) -> bytes:
        return self.clips.say(text, self.scenario.voice)

    async def run(self, url: str, user: str, password: str, call_sid: str, number: str) -> str:
        """Makes the call and returns the gateway's close reason."""
        token = base64.b64encode(f"{user}:{password}".encode()).decode()
        headers = {"Authorization": f"Basic {token}"}
        async with connect(url, additional_headers=headers, compression=None, proxy=None) as ws:
            start = {
                "stream_sid": call_sid,
                "call_sid": call_sid,
                "account_sid": "bench",
                "from": number,
                "to": config.DEMO_LINE,
                "media_format": {"encoding": "base64", "sample_rate": str(RATE)},
            }
            await ws.send(json.dumps({"event": "start", "stream_sid": call_sid, "start": start}))
            phone = self.phone = Phone(ws, self.seed)
            self.began = time.perf_counter()
            tasks = [asyncio.create_task(phone.listen()), asyncio.create_task(phone.send_loop())]
            try:
                async with asyncio.timeout(MAX_CALL_S):
                    await self._script(phone)
                    await ws.send(json.dumps({"event": "stop", "stop": {"reason": "done"}}))
                    await asyncio.wait_for(phone.closed.wait(), 10)
            except CallEnded:
                if phone.close_reason not in CLOSED_BY_AGENT:
                    reason = phone.close_reason or "no reason"
                    raise RuntimeError(f"closed by the gateway: {reason}") from None
            finally:
                self.ended = time.perf_counter()
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
            return phone.close_reason

    async def _speak(self, kind: str, text: str, lookup: bool = False) -> None:
        said = Utterance(kind, text, lookup)
        pcm = self._clip(text)
        self.utterances.append(said)
        await self.phone.play(_pieces(pcm, said))

    def _since(self) -> float:
        return self.utterances[-1].end if self.utterances else self.began

    async def _turn(self) -> None:
        await self.phone.wait_turn(self._since(), quiet_needed(self.utterances))
        await self.phone.sleep(THINK_S)

    async def _script(self, phone: Phone) -> None:
        for beat in self.scenario.beats:
            if isinstance(beat, Say):
                await self._turn()
                await self._speak("say", beat.text, beat.lookup)
            elif isinstance(beat, Pause):
                await self._turn()
                await self._pause(beat)
            elif isinstance(beat, Interrupt):
                if not await phone.wait_talking(
                    self._since(), beat.after_s, quiet_needed(self.utterances)
                ):
                    await phone.sleep(THINK_S)
                await self._speak("interrupt", beat.text, beat.lookup)
            elif isinstance(beat, Murmur):
                # Nothing to murmur at if the agent has already finished.
                if await phone.wait_talking(
                    self._since(), beat.after_s, quiet_needed(self.utterances)
                ):
                    await self._speak("murmur", beat.text)
            elif isinstance(beat, Silence):
                await self._turn()
                await phone.sleep(beat.seconds)
        await phone.wait_turn(self._since(), quiet_needed(self.utterances))

    async def _pause(self, beat: Pause) -> None:
        said = Utterance("pause", f"{beat.part1} {beat.part2}", beat.lookup)
        first = _pieces(self._clip(beat.part1), said)
        second = _pieces(self._clip(beat.part2), said)
        next(p for p in reversed(first) if p.voiced).mark = "gap_start"
        second[0].mark = "part2_start"
        rng = np.random.default_rng(self.seed + 1)
        gap = [_Piece(noise_frame(rng), False) for _ in range(round(beat.gap_s / FRAME_S))]
        self.utterances.append(said)
        await self.phone.play(first + gap + second)

    def recording(self) -> np.ndarray:
        """Stereo: the caller left, the agent right."""
        phone = self.phone
        length = int((max(self.ended, phone.ear.play_end) - self.began) * RATE) + RATE
        stereo = np.zeros((length, 2), dtype="<i2")
        for column, track in enumerate((phone.sent, phone.ear.agent)):
            position = 0
            for frame in track:
                samples = np.frombuffer(frame.pcm, dtype="<i2")
                offset = round((frame.t - self.began) * RATE)
                if abs(offset - position) < RATE // 20:
                    offset = position  # smooth out scheduling jitter
                offset = max(0, min(offset, length - samples.size))
                stereo[offset : offset + samples.size, column] = samples
                position = offset + samples.size
        return stereo
