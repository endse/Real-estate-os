"""Ring two versions of the agent with the same callers and compare them.

From services/backend: uv run python ../../evals/bench/run.py --repeats 3
"""

import argparse
import asyncio
import ctypes
import hashlib
import json
import os
import shutil
import sys
import uuid
import zlib
from datetime import datetime
from pathlib import Path

import arms as arm_tools
import config
import report
import score
from audio import Clips, read_wav, wav_bytes
from beats import Interrupt, Murmur, Pause, Say
from caller import Caller
from database import PREFIX, Databases, with_database
from gemini import DailyLimit, Gemini, GeminiError
from judge import Judge
from measure import clip_frames, measure
from scenarios import SCENARIOS, pick

ATTEMPTS = 2
FAILED_ENDS = {"connect_failed", "provider_error", "error"}
SAVE_WAIT_S = 30.0


def _write_json(path: Path, value: object) -> None:
    path.write_text(json.dumps(value, ensure_ascii=False, indent=1), encoding="utf-8")


class Bench:
    def __init__(self, secrets: dict[str, str], out: Path) -> None:
        self.arms: dict[str, arm_tools.Arm] = {}
        self.secrets, self.out = secrets, out
        self.run_id = f"{datetime.now():%m%d%H%M%S}_{uuid.uuid4().hex[:4]}"
        self.work = config.CACHE / "runs" / self.run_id
        self.dbs = Databases(secrets["DATABASE_OWNER_URL"])
        self.recorded = Clips(config.AUDIO)
        self.template = f"{PREFIX}{self.run_id}_tpl"
        self.gateways: dict[tuple[str, int], arm_tools.Gateway] = {}
        self._starting = asyncio.Lock()
        self.failures: list[str] = []
        self.clips: dict[str, set[bytes]] = {}

    def _env(self, database: str, data: Path) -> dict[str, str]:
        return {
            "GEMINI_API_KEY": self.secrets["GEMINI_API_KEY"],
            "DATABASE_URL": with_database(self.secrets["DATABASE_URL"], database),
            "DATABASE_OWNER_URL": with_database(self.secrets["DATABASE_OWNER_URL"], database),
            "DATA_DIR": str(data),
        }

    async def seed(self) -> None:
        """One template, made by the first arm's code, so every call starts from the same data."""
        base = next(iter(self.arms.values()))
        await self.dbs.create(self.template)
        env = self._env(self.template, self.work / "seed")
        await arm_tools.run_step(base, ["-m", "alembic", "upgrade", "head"], env)
        await arm_tools.run_step(base, ["-m", "app.cli", "seed-demo"], env)
        listings = ["-m", "app.cli", "add-demo-properties", "--org", config.DEMO_SLUG]
        await arm_tools.run_step(base, listings, env)

    async def gateway(self, arm: str, repeat: int) -> tuple[arm_tools.Gateway, str]:
        database = f"{PREFIX}{self.run_id}_{list(self.arms).index(arm)}_r{repeat}"
        async with self._starting:
            gateway = self.gateways.get((arm, repeat))
            if gateway and gateway.alive:
                return gateway, database
            env = self._env(database, self.work / f"data-{arm}-r{repeat}")
            if database not in self.dbs.made:
                await self.dbs.create(database, template=self.template)
                # A newer version may bring its own migrations.
                await arm_tools.run_step(self.arms[arm], ["-m", "alembic", "upgrade", "head"], env)
            del env["DATABASE_OWNER_URL"]  # a running server never has it
            log = self.out / "calls" / f"gateway-{arm}-r{repeat}.log"
            gateway = arm_tools.Gateway(self.arms[arm], env, log)
            self.gateways[arm, repeat] = gateway
            await gateway.start()
            return gateway, database

    async def attempt(self, scenario, arm: str, repeat: int, attempt: int) -> dict:
        stem = f"{scenario.name}__{arm}__r{repeat}__a{attempt}"
        record = {
            "scenario": scenario.name,
            "arm": arm,
            "repeat": repeat,
            "attempt": attempt,
            "booking": scenario.booking,
            "lang": scenario.lang,
            "date": f"{datetime.now():%A %d %B %Y}",
            "failure": None,
        }
        seed = zlib.crc32(f"{scenario.name}:{repeat}".encode())
        caller = Caller(scenario, self.recorded, seed)
        try:
            gateway, database = await self.gateway(arm, repeat)
            sid = f"bench-{self.run_id}-{stem}"
            number = f"+9198{(seed + attempt) % 10**8:08d}"
            record["close_reason"] = await caller.run(
                gateway.url, gateway.user, gateway.password, sid, number
            )
            record["db"] = await self._outcome(database, sid)
            if not caller.phone.ear.agent:
                record["failure"] = "no agent audio"
            elif record["db"] is None:
                record["failure"] = "the call was not saved"
            elif record["db"]["end_reason"] in FAILED_ENDS:
                record["failure"] = f"ended with {record['db']['end_reason']}"
                if why := gateway.last_line(record["db"]["end_reason"]):
                    record["failure"] += f" ({why})"
        except Exception as error:  # reported and retried, never dropped
            record["failure"] = config.redact(f"{type(error).__name__}: {error}")[:600]
        if caller.phone:
            phone, zero = caller.phone, caller.began
            record["measures"] = measure(
                phone.ear.agent,
                caller.utterances,
                self.clips[arm],
                caller.ended,
                phone.ear.clears,
            )
            record["said"] = [
                {"kind": u.kind, "text": u.text, "at_s": round(u.start - zero, 2)}
                for u in caller.utterances
            ]
            record["duration_s"] = round(caller.ended - zero, 1)
            record["recording"] = f"{stem}.wav"
            (self.out / "calls" / record["recording"]).write_bytes(wav_bytes(caller.recording()))
        _write_json(self.out / "calls" / f"{stem}.json", record)
        return record

    async def _outcome(self, database: str, sid: str) -> dict | None:
        for _ in range(int(SAVE_WAIT_S / 0.5)):
            if found := await self.dbs.outcome(database, sid):
                return found
            await asyncio.sleep(0.5)
        return None

    async def call(self, scenario, arm: str, repeat: int) -> None:
        for attempt in range(1, ATTEMPTS + 1):
            record = await self.attempt(scenario, arm, repeat, attempt)
            label = f"{scenario.name} {arm} r{repeat} attempt {attempt}"
            if not record["failure"]:
                print(f"done   {label}: {record['duration_s']} s", flush=True)
                return
            self.failures.append(f"{label}: {record['failure']}")
            print(f"FAILED {label}: {record['failure']}", flush=True)

    async def close(self) -> None:
        for gateway in self.gateways.values():
            gateway.stop()
        await self.dbs.drop_all()
        shutil.rmtree(self.work, ignore_errors=True)


def arm_specs(args: argparse.Namespace) -> dict[str, dict]:
    """The two arms of this run, in order."""
    specs = dict(config.DEFAULT_ARMS)
    if args.arms_file:
        specs = json.loads(Path(args.arms_file).read_text(encoding="utf-8"))
    names = [n.strip() for n in args.arms.split(",")]
    if len(names) != 2:
        raise SystemExit("Give two arms. An arm may be repeated: --arms before,before")
    if unknown := [n for n in names if n not in specs]:
        raise SystemExit(f"Unknown arms {unknown}. Known: {', '.join(specs)}")
    # The same arm twice compares a version with itself, under a second name.
    second = f"{names[1]}_again" if names[0] == names[1] else names[1]
    return {names[0]: specs[names[0]], second: specs[names[1]]}


async def calls(args: argparse.Namespace, secrets: dict, out: Path) -> None:
    specs = arm_specs(args)
    scenarios = pick(args.scenarios)
    recorded = Clips(config.AUDIO)
    missing = [s.name for s in scenarios if not all(recorded.has(t, s.voice) for t in texts(s))]
    if missing:
        raise SystemExit(f"Lines not recorded for {', '.join(missing)}: run make_audio.py")
    (out / "calls").mkdir(parents=True, exist_ok=True)
    bench = Bench(secrets, out)
    gate = asyncio.Semaphore(args.parallel)
    try:
        for name, spec in specs.items():
            arm = arm_tools.snapshot(name, spec, bench.work / "src")
            bench.arms[name] = arm
            bench.clips[name] = clip_frames(arm.root)
            print(f"{name}: {arm.revision}, {len(bench.clips[name])} clip frames", flush=True)
        print("seeding the template database", flush=True)
        await bench.seed()
        names, jobs = list(specs), []
        for repeat in range(1, args.repeats + 1):
            for index, scenario in enumerate(scenarios):
                # before, after, after, before, ...: neither arm is always first.
                order = names if (index + repeat) % 2 == 0 else names[::-1]
                jobs += [(scenario, arm, repeat) for arm in order]

        async def one(job: tuple) -> None:
            async with gate:
                await bench.call(*job)

        async with asyncio.TaskGroup() as group:
            for job in jobs:
                group.create_task(one(job))
    finally:
        _write_json(
            out / "run.json",
            {
                "started": bench.run_id,
                "arms": {
                    n: {"ref": a.ref, "revision": a.revision, "env": a.env}
                    for n, a in bench.arms.items()
                },
                "repeats": args.repeats,
                "scenarios": [s.name for s in scenarios],
                "failures": bench.failures,
            },
        )
        await bench.close()


def final_attempts(out: Path) -> list[dict]:
    found: dict[tuple, dict] = {}
    for path in sorted((out / "calls").glob("*__a*.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        key = (record["scenario"], record["arm"], record["repeat"])
        if key not in found or record["attempt"] > found[key]["attempt"]:
            found[key] = record
    return list(found.values())


async def rescore(out: Path, judge: Judge | None) -> dict:
    """Text checks, judges and the report, from the saved calls. No gateway is needed."""
    run = json.loads((out / "run.json").read_text(encoding="utf-8"))
    records = final_attempts(out)
    goals = {s.name: s.goal for s in SCENARIOS}
    missing: list[str] = []
    good = [r for r in records if not r["failure"]]
    for record in good:
        record["checks"] = score.check_text(record["db"]["transcript"], record["lang"])
        record.pop("judge", None)

    async def ask(what: str, work) -> object:
        try:
            return await work
        except (DailyLimit, GeminiError) as error:
            missing.append(f"{what}: {config.redact(str(error))}")
            return None

    # One request at a time: the free tier's limits are per minute and per day.
    for scenario in sorted({r["scenario"] for r in good}) if judge else []:
        calls_of = {anonymous(r["recording"]): r for r in good if r["scenario"] == scenario}
        blocks = {
            i: score.call_block(i, r["db"]["transcript"], r["db"]["tools"], r["date"])
            for i, r in calls_of.items()
        }
        what = f"transcripts of {scenario}"
        verdicts = await ask(what, score.judge_scenario(judge, goals[scenario], blocks))
        if verdicts is None:
            continue
        for ident, record in calls_of.items():
            if ident in verdicts:
                record["judge"] = verdicts[ident]
            else:
                missing.append(f"{what}: no verdict for {record['recording']}")
    for record in good:
        stem = record["recording"].removesuffix(".wav")
        _write_json(out / "calls" / f"{stem}.json", record)

    names = list(run["arms"])
    by_key = {(r["scenario"], r["repeat"], r["arm"]): r for r in good}
    pairs: list[dict] = []
    for scenario, repeat in sorted({k[:2] for k in by_key}) if judge else []:
        both = [by_key.get((scenario, repeat, a)) for a in names]
        if not all(both):
            continue
        audio = tuple(score.mono(read_wav(out / "calls" / r["recording"])[0]) for r in both)
        work = score.judge_pair(
            judge, (names[0], names[1]), audio, score.first_is_a(scenario, repeat)
        )
        if verdict := await ask(f"audio pair {scenario} r{repeat}", work):
            pairs.append({"scenario": scenario, "repeat": repeat, **verdict})
    _write_json(out / "pairs.json", pairs)
    if not judge:
        missing.append("everything: --no-judge")
    run.update(missing=missing, judge_model=judge.model if judge else None)
    run["requests"] = dict(judge.gemini.used) if judge else {}
    return report.write(out, records, pairs, run)


def anonymous(recording: str) -> str:
    """An id that does not show the arm."""
    return hashlib.sha256(recording.encode()).hexdigest()[:8]


def texts(scenario) -> list[str]:
    found = []
    for beat in scenario.beats:
        if isinstance(beat, Pause):
            found += [beat.part1, beat.part2]
        elif isinstance(beat, Say | Interrupt | Murmur):
            found.append(beat.text)
    return found


def parse(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--arms", default="before,after")
    parser.add_argument("--arms-file", help="JSON: name -> {ref, env}")
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--scenarios", default="all", help="all, or names separated by commas")
    parser.add_argument("--parallel", type=int, default=2)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--score-only", type=Path, metavar="DIR")
    parser.add_argument("--no-judge", action="store_true", help="text checks only")
    parser.add_argument("--judge-model", default=config.JUDGE_MODEL)
    return parser.parse_args(argv)


async def main(args: argparse.Namespace) -> None:
    secrets = config.load_secrets()
    out = args.score_only or args.out or config.RESULTS / f"{datetime.now():%Y%m%d-%H%M%S}"
    out = out.resolve()
    if not args.score_only:
        if (out / "run.json").exists():
            raise SystemExit(f"{out} already holds a run")
        await calls(args, secrets, out)
    print("scoring", flush=True)
    gemini = Gemini(secrets["GEMINI_API_KEY"])
    try:
        judge = None if args.no_judge else Judge(gemini, args.judge_model, config.CACHE / "judge")
        summary = await rescore(out, judge)
    finally:
        await gemini.close()
    used = ", ".join(f"{m}: {n}" for m, n in gemini.used.items()) or "none"
    print(f"judge requests used: {used}")
    if missing := summary["run"]["missing"]:
        print(f"PARTIAL: {len(missing)} judgements missing; first: {missing[0]}")
    print(f"report: {out / 'report.md'}")


if __name__ == "__main__":
    config.utf8()
    os.environ["PYTHONUTF8"] = "1"
    if sys.platform == "win32":  # 20 ms frames need better than the default 15.6 ms timer
        ctypes.windll.winmm.timeBeginPeriod(1)
    try:
        asyncio.run(main(parse()))
    except KeyboardInterrupt:
        sys.exit("interrupted: gateways stopped and benchmark databases dropped")
    except Exception as error:  # the text could hold a connection string
        errors = error.exceptions if isinstance(error, ExceptionGroup) else [error]
        for each in errors:
            print(config.redact(f"{type(each).__name__}: {each}"), file=sys.stderr)
        sys.exit(1)
