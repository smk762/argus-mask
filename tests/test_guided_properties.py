"""Property tests and a model-based test for a guided face's build record (#291).

``test_guided.py`` walks the known paths one by one. These generate the rest: any checks, any order of steps,
re-runs and overrules, and after each one the record must say what a much smaller model of the three rules says
(``editor/guided.py``): a step runs only on settled ground, a refusal is never passed, a result goes stale by itself.

The model is the test's own: its copy of the flow, its own standing and staleness. It shares no code with the record.
"""

from __future__ import annotations

import hashlib
import shutil
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from hypothesis import example, given, settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, initialize, invariant, rule, run_state_machine_as_test
from pydantic import ValidationError

from argus_mask.editor.guided import (
    GUIDED_DIR,
    RECORD_NAME,
    STEPS,
    CannotOverrule,
    Check,
    GuidedBuild,
    GuidedError,
    GuidedStore,
    NotReady,
    StepResult,
)

T0 = datetime(2026, 11, 23, 9, 0, tzinfo=UTC)
BUILD = "guide"
CANDIDATES = ("c1", "c2")

# The flow as the test knows it: each step, whose it is, and what must be settled first. Not read from the code.
FLOW: dict[str, tuple[str, tuple[str, ...]]] = {
    "source": ("candidate", ()),
    "portrait": ("candidate", ("source",)),
    "build": ("candidate", ("source", "portrait")),
    "likeness": ("candidate", ("build",)),
    "rest": ("candidate", ("build",)),
    "turns": ("candidate", ("build",)),
    "speech": ("candidate", ("build", "rest")),
    "age": ("candidate", ("build",)),
    "pick": ("pick", ("likeness", "rest", "turns", "speech", "age")),
    "scene": ("face", ("pick",)),
    "save": ("face", ("pick", "scene")),
}
SETTLED = {"passed", "overruled"}
NEVER_SETTLED = {"failed", "refused", "not_checked"}  # no overrule gets a step past one of these

# One check as the model holds it: its name, its verdict, whether it is required.
Spec = tuple[str, str, bool]
NAMES = ("face", "text", "age")
VERDICTS = ("passed", "advisory", "refused", "failed", "not_checked")


def specs_of(verdicts: st.SearchStrategy[str]) -> st.SearchStrategy[list[Spec]]:
    return st.lists(
        st.tuples(st.sampled_from(NAMES), verdicts, st.booleans()), max_size=3, unique_by=lambda spec: spec[0]
    )


check_specs = specs_of(st.sampled_from(VERDICTS))
# For a run of steps: mostly passes and advisories, or no build would get far enough for the later rules to be tried.
walk_specs = st.just([]) | specs_of(st.sampled_from(("passed",) * 6 + ("advisory",) * 3 + VERDICTS))


def a_check(spec: Spec) -> Check:
    name, verdict, required = spec
    return Check(name=name, verdict=verdict, reason="" if verdict == "passed" else f"{name} said so", required=required)


def can_overrule(spec: Spec) -> bool:
    return spec[1] == "advisory" or (spec[1] == "not_checked" and not spec[2])


def standing_of(specs: list[Spec], over: set[str]) -> str:
    """The model's standing: the worst thing any check found, an open advisory, then whether anyone overruled."""
    for worst in ("failed", "refused"):
        if any(verdict == worst for _, verdict, _ in specs):
            return worst
    if any(verdict == "not_checked" and required for _, verdict, required in specs):
        return "not_checked"
    if any(can_overrule(spec) and spec[0] not in over for spec in specs):
        return "advisory"
    return "overruled" if over else "passed"


def whose(step: str, candidate: str | None) -> str | None:
    """Whose result a step's is: a candidate's own, or the one there is (the pick, the face's)."""
    return candidate if FLOW[step][0] == "candidate" else None


def a_result(step: str, candidate: str | None, specs: list[Spec], found: int, **over: object) -> StepResult:
    return StepResult(
        step=step,
        candidate=None if FLOW[step][0] == "face" else candidate,
        checks=[a_check(spec) for spec in specs],
        scores={"found": float(found)},
        **over,
    )


def test_the_flow_here_is_the_records() -> None:
    """The model's copy of the flow is still the record's: a change to the steps is made in both, on purpose."""
    assert {name: (step.per, step.needs) for name, step in STEPS.items()} == FLOW


# ---- a result's standing ---------------------------------------------------------------------------


@given(specs=check_specs, pick=st.data())
def test_a_results_standing_is_the_worst_its_checks_found(specs: list[Spec], pick: st.DataObject) -> None:
    open_ = [spec[0] for spec in specs if can_overrule(spec)]
    over = set(pick.draw(st.lists(st.sampled_from(open_), unique=True)) if open_ else [])
    overruled = [{"check": name, "reason": "seen, and fine", "at": T0} for name in sorted(over)]
    result = a_result("source", "c1", specs, 0, overruled=overruled)
    assert result.standing == standing_of(specs, over)
    # The order the checks came in decides nothing.
    shuffled = pick.draw(st.permutations(specs))
    assert a_result("source", "c1", list(shuffled), 0, overruled=overruled).standing == result.standing
    # Nor does an overrule change what the step found.
    assert result.digest == a_result("source", "c1", specs, 0).digest


@given(specs=check_specs, named=st.sampled_from([*NAMES, "other"]))
def test_a_result_cannot_be_made_overruling_anything_but_an_advisory(specs: list[Spec], named: str) -> None:
    allowed = any(spec[0] == named and can_overrule(spec) for spec in specs)
    overruled = [{"check": named, "reason": "let it through", "at": T0}]
    try:
        result = a_result("source", "c1", specs, 0, overruled=overruled)
    except ValidationError:
        assert not allowed
        return
    assert allowed
    record = GuidedBuild(id=BUILD, created=T0, updated=T0)
    with pytest.raises(GuidedError):  # and even a sound one does not arrive overruled
        record.put(result, at=T0)
    assert record.results == []


# ---- the record, after any run of steps --------------------------------------------------------------

steps_ = st.sampled_from(list(FLOW))
candidates_ = st.sampled_from(CANDIDATES)
puts = st.tuples(st.just("put"), steps_, candidates_, walk_specs, st.integers(0, 2))
overrules = st.tuples(st.just("overrule"), steps_, candidates_, st.sampled_from(NAMES))
# The flow in order with nothing found wrong: a record that got somewhere, for the later rules to be tried on.
straight = st.builds(
    lambda candidate, upto: [("put", step, candidate, [], 0) for step in list(FLOW)[:upto]],
    candidates_,
    st.integers(0, len(FLOW)),
)
histories = st.builds(
    lambda first, second, rest: [*first, *second, *rest], straight, straight, st.lists(puts | overrules, max_size=12)
)


def played(history: list[tuple]) -> GuidedBuild:
    """A record after *history*: each put and overrule in turn, the refused ones leaving it as it was."""
    record = GuidedBuild(id=BUILD, created=T0, updated=T0)
    for n, (kind, step, candidate, *rest) in enumerate(history):
        at = T0 + timedelta(minutes=n + 1)
        try:
            if kind == "put":
                record.put(a_result(step, candidate, rest[0], rest[1]), at=at)
            else:
                record.overrule(step, rest[0], "seen, and fine", at=at, candidate=whose(step, candidate))
        except GuidedError:
            pass
    return record


def statuses(record: GuidedBuild) -> dict[tuple[str, str | None], str]:
    return {(r.step, whose(r.step, r.candidate)): record.status(r.step, r.candidate) for r in record.results}


@given(history=histories, step=steps_, candidate=candidates_, specs=check_specs, found=st.integers(0, 2))
def test_put_succeeds_only_when_nothing_blocks_it(
    history: list[tuple], step: str, candidate: str, specs: list[Spec], found: int
) -> None:
    record = played(history)
    before = record.model_dump()
    needs = [(need, whose(need, candidate)) for need in FLOW[step][1]]
    unsettled = [need for need, of in needs if record.status(need, of) not in SETTLED]
    blockers = record.blockers(step, candidate)
    assert len(blockers) == len(unsettled)  # one reason for each step in the way, and none for a settled one
    try:
        kept = record.put(a_result(step, candidate, specs, found), at=T0 + timedelta(days=1))
    except NotReady:
        assert blockers and record.model_dump() == before  # refused, and the record is as it was
        return
    assert not blockers
    assert record.get(step, whose(step, candidate)) == kept
    assert kept.after == {need: record.get(need, of).digest for need, of in needs}
    assert record.status(step, whose(step, candidate)) == standing_of(specs, set())


@given(history=histories, step=steps_, candidate=candidates_, specs=check_specs, found=st.integers(0, 2))
# The pick is one result for the build: choosing the other candidate changes it, so the scene and the save go stale.
@example(
    history=[("put", step, c, [], 0) for c in CANDIDATES for step in FLOW],
    step="pick",
    candidate="c1",
    specs=[],
    found=0,
)
def test_a_step_run_again_makes_what_ran_on_it_stale_only_if_it_found_something_else(
    history: list[tuple], step: str, candidate: str, specs: list[Spec], found: int
) -> None:
    record = played(history)
    of = whose(step, candidate)
    old = record.get(step, of)
    before = statuses(record)
    ran_on_it = [
        r
        for r in record.results
        if step in FLOW[r.step][1]
        and whose(step, r.candidate) == of
        and old is not None
        and r.after[step] == old.digest
    ]
    try:
        kept = record.put(a_result(step, candidate, specs, found), at=T0 + timedelta(days=1))
    except NotReady:
        return
    after = statuses(record)
    if old is not None and kept.digest == old.digest:
        if (
            before.pop((step, of)) != "stale"
        ):  # (a stale step found the same on new ground: what ran on it stands again)
            del after[step, of]  # its own standing may have changed: its overrules are gone
            assert after == before  # found the same: nothing that ran on it changes
        return
    for result in ran_on_it:
        assert record.status(result.step, result.candidate) == "stale", result.step
    # And everything further on, which ran on something now stale.
    for result in record.results:
        if any(record.status(need, whose(need, result.candidate)) == "stale" for need in FLOW[result.step][1]):
            assert record.status(result.step, result.candidate) == "stale", result.step
    # A stale step blocks what needs it, and cannot be overruled into standing.
    for result in ran_on_it:
        for spec in NAMES:
            with pytest.raises(GuidedError):
                record.overrule(
                    result.step, spec, "go on anyway", at=T0, candidate=whose(result.step, result.candidate)
                )


@given(history=histories, reasons=st.lists(st.text(max_size=12), min_size=1, max_size=4))
def test_overrule_never_settles_a_failed_refused_or_unchecked_step(history: list[tuple], reasons: list[str]) -> None:
    record = played(history)
    for result in list(record.results):
        of = whose(result.step, result.candidate)
        was = result.standing
        done = []
        for n, name in enumerate([*NAMES, "other"]):
            try:
                record.overrule(result.step, name, reasons[n % len(reasons)], at=T0 + timedelta(days=1), candidate=of)
            except GuidedError:
                continue
            done.append(name)
        now = record.get(result.step, of)
        assert [o.check for o in now.overruled] == [o.check for o in result.overruled] + done
        for name in done:  # and a check is overruled once
            with pytest.raises(CannotOverrule):
                record.overrule(result.step, name, "and again", at=T0 + timedelta(days=2), candidate=of)
        assert record.get(result.step, of) == now
        if was in NEVER_SETTLED:
            assert now.standing == was
            assert record.status(result.step, of) not in SETTLED
    for result in record.results:
        if record.status(result.step, result.candidate) in SETTLED:
            # Settled means every check passed, or was an advisory a person overruled with a reason.
            over = {o.check: o for o in result.overruled}
            for check in result.checks:
                assert check.verdict == "passed" or (check.overrulable and over[check.name].reason.strip()), check


# ---- the store: steps, re-runs and overrules in any order, against the model --------------------------


class Kept:
    """What the model keeps of one result."""

    def __init__(self, step: str, candidate: str | None, specs: list[Spec], found: object, ran_on: dict) -> None:
        self.step, self.candidate, self.specs = step, candidate, specs
        self.found = found  # what the step found: two results are the same finding only if this is equal
        self.ran_on = ran_on  # each step it needed -> what that step had found then
        self.over: set[str] = set()


class GuidedRecord(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        self.assets = Path(tempfile.mkdtemp(prefix="guided-model-"))
        self.now = T0
        self.store = GuidedStore(self.assets, clock=lambda: self.now)
        self.model: dict[tuple[str, str | None], Kept] = {}
        self.files: dict[str, bytes] = {}
        self.changed = T0  # when the record last took a change: a refused one never moves it

    def teardown(self) -> None:
        shutil.rmtree(self.assets, ignore_errors=True)

    @initialize()
    def create(self) -> None:
        self.twin = self.store.create(BUILD, "A guide")  # the same record kept in memory, changed beside the store

    # -- the model's own rules --

    def _stale(self, kept: Kept) -> bool:
        for need in FLOW[kept.step][1]:
            under = self.model.get((need, whose(need, kept.candidate)))
            if under is None or kept.ran_on[need] != under.found or self._stale(under):
                return True
        return False

    def _status(self, step: str, candidate: str | None) -> str:
        kept = self.model.get((step, whose(step, candidate)))
        if kept is None:
            return "missing"
        return "stale" if self._stale(kept) else standing_of(kept.specs, kept.over)

    def _in_the_way(self, step: str, candidate: str | None) -> list[str]:
        return [need for need in FLOW[step][1] if self._status(need, whose(need, candidate)) not in SETTLED]

    # -- what can happen to a build --

    @rule(
        step=steps_,
        candidate=candidates_,
        specs=walk_specs,
        found=st.integers(0, 2),
        took=st.integers(0, 9),
        made=st.none() | st.sampled_from([b"", b"one", b"two"]),
    )
    def run_a_step(
        self, step: str, candidate: str, specs: list[Spec], found: int, took: int, made: bytes | None
    ) -> None:
        self.now += timedelta(minutes=1)
        mine = None if FLOW[step][0] == "face" else candidate
        file = f"{mine or 'face'}/{step}.bin"
        outputs = [] if made is None else [GuidedStore.artifact("made", file, made)]
        # How the run went is no part of what it found: `took` never makes a result new.
        result = a_result(step, candidate, specs, found, outputs=outputs, run={"took": took}, started=self.now)
        files = None if made is None else {file: made}
        blocked = self._in_the_way(step, candidate)
        if blocked:
            with pytest.raises(NotReady):
                self.store.put(BUILD, result, files)
            with pytest.raises(NotReady):
                self.twin.put(result, at=self.now)
            return
        kept = self.store.put(BUILD, result, files)
        assert kept == self.twin.put(result, at=self.now)
        ran_on = {need: self.model[need, whose(need, candidate)].found for need in FLOW[step][1]}
        self.model[step, whose(step, candidate)] = Kept(step, mine, specs, (mine, tuple(specs), found, made), ran_on)
        self.changed = self.now
        if made is not None:
            self.files[file] = made

    @rule(nth=st.integers(0, 40), took=st.integers(10, 19))
    def run_a_step_again_and_find_the_same(self, nth: int, took: int) -> None:
        """A step there is a result for, run again with the same finding: nothing that ran on it changes. (Unless
        the step was itself stale: then what ran on that same finding stands again, which the model says too.)"""
        if not self.model:
            return
        kept = sorted(self.model.values(), key=lambda k: (k.step, k.candidate or ""))[nth % len(self.model)]
        candidate, specs, found, made = kept.found
        own = (kept.step, whose(kept.step, candidate))
        was_stale = self._stale(kept)
        before = {key: self._status(*key) for key in self.model if key != own}
        self.run_a_step(kept.step, candidate or CANDIDATES[0], list(specs), found, took, made)
        if not was_stale:
            assert {key: self._status(*key) for key in before} == before

    @rule(candidate=candidates_, specs=walk_specs, found=st.integers(0, 2))
    def run_the_next_step(self, candidate: str, specs: list[Spec], found: int) -> None:
        """The first step of the flow not yet settled for *candidate*: without this a random walk rarely reaches
        the pick, the scene and the save, where a result is the build's and not a candidate's."""
        step = next((s for s in FLOW if self._status(s, candidate) not in SETTLED), "save")
        self.run_a_step(step, candidate, specs, found, 0, None)

    @rule(nth=st.integers(0, 120), reason=st.sampled_from(["seen, and fine", " it is a drawing ", "   "]))
    def overrule_a_check_there_is(self, nth: int, reason: str) -> None:
        """A check some result has, whatever it found and whether or not it is overruled already."""
        there = sorted((k.step, k.candidate or CANDIDATES[0], spec[0]) for k in self.model.values() for spec in k.specs)
        if there:
            self.overrule(*there[nth % len(there)], reason)

    @rule(
        step=steps_,
        candidate=candidates_,
        check=st.sampled_from([*NAMES, "other"]),
        reason=st.sampled_from(["seen, and fine", " it is a drawing ", "", "   "]),
    )
    def overrule(self, step: str, candidate: str, check: str, reason: str) -> None:
        self.now += timedelta(minutes=1)
        of = whose(step, candidate)
        kept = self.model.get((step, of))
        spec = next((s for s in kept.specs if s[0] == check), None) if kept else None
        if kept is None or (spec is None and not self._stale(kept)):
            refused: type[Exception] | None = GuidedError
        elif self._stale(kept) or not can_overrule(spec) or check in kept.over:
            refused = CannotOverrule
        elif not reason.strip():
            refused = GuidedError
        else:
            refused = None
        if refused is not None:
            for record_overrule in (
                lambda: self.store.overrule(BUILD, step, check, reason, candidate=of),
                lambda: self.twin.overrule(step, check, reason, at=self.now, candidate=of),
            ):
                with pytest.raises(GuidedError) as caught:
                    record_overrule()
                assert isinstance(caught.value, CannotOverrule) == (refused is CannotOverrule)
            return
        after = self.store.overrule(BUILD, step, check, reason, candidate=of)
        assert after == self.twin.overrule(step, check, reason, at=self.now, candidate=of)
        assert after.overruled[-1].reason == reason.strip() and after.overruled[-1].at == self.now
        kept.over.add(check)
        self.changed = self.now

    # -- what must hold after each --

    @invariant()
    def the_statuses_are_the_ones_the_record_derives(self) -> None:
        record = self.store.load(BUILD)
        view = record.view()
        for step in FLOW:
            for candidate in CANDIDATES if FLOW[step][0] == "candidate" else (None,):
                want = self._status(step, candidate)
                assert record.status(step, candidate) == want, (step, candidate)
                if FLOW[step][0] == "candidate":
                    shown = view["candidates"].get(candidate, {}).get("steps", {}).get(step, {"status": "missing"})
                    assert shown["status"] == want, (step, candidate)
        for candidate in CANDIDATES:
            for step in FLOW:
                assert len(record.blockers(step, candidate)) == len(self._in_the_way(step, candidate)), (
                    step,
                    candidate,
                )
        assert view["face"]["pick"]["status"] == self._status("pick", None)
        for raw, result in zip(view["results"], record.results, strict=True):
            assert raw["status"] == self._status(result.step, result.candidate)
        # A settled step never hides a refusal, a failure or a required check that could not run.
        for (step, of), kept in self.model.items():
            if self._status(step, of) in SETTLED:
                assert not {"refused", "failed"} & {v for _, v, _ in kept.specs}
                assert not any(v == "not_checked" and required for _, v, required in kept.specs)

    @invariant()
    def a_reload_is_the_record_in_memory(self) -> None:
        loaded = self.store.load(BUILD)
        assert loaded == self.twin
        assert (loaded.created, loaded.updated) == (T0, self.changed)
        assert loaded.model_dump(mode="json") == self.twin.model_dump(mode="json")
        again = GuidedBuild.model_validate_json((self.assets / GUIDED_DIR / BUILD / RECORD_NAME).read_text("utf-8"))
        assert again == self.twin
        builds, refused = self.store.scan()
        assert builds == [self.twin] and refused == {}

    @invariant()
    def the_files_are_the_ones_the_record_names(self) -> None:
        directory = self.assets / GUIDED_DIR / BUILD
        on_disk = {str(p.relative_to(directory)): p.read_bytes() for p in directory.rglob("*") if p.is_file()}
        on_disk.pop(RECORD_NAME)
        assert on_disk == self.files  # nothing half-written, held or journalled is left behind
        for result in self.store.load(BUILD).results:
            for artifact in result.outputs:
                assert hashlib.sha256(on_disk[artifact.file]).hexdigest() == artifact.sha256, artifact.file


def test_no_order_of_steps_reruns_and_overrules_breaks_the_record() -> None:
    # Half the profile's budget, each example a run of forty steps: `deep` deepens it as it does the others.
    budget = settings(max_examples=max(50, settings().max_examples // 2), stateful_step_count=40, deadline=None)
    run_state_machine_as_test(GuidedRecord, settings=budget)
