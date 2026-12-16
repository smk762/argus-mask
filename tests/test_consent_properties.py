"""Property tests and a model-based test for consent records (#291): which record a hash's first characters name,
when a consented voice may be used, and what the store keeps through any order of creates and revocations.

Synthetic fixtures only, as in ``test_consent.py``: each release is a hash of nothing, each subject a placeholder.
"""

from __future__ import annotations

import shutil
import tempfile
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path

import pytest
from hypothesis import event, example, given, settings
from hypothesis import strategies as st
from hypothesis.stateful import RuleBasedStateMachine, invariant, rule, run_state_machine_as_test

from argus_mask.consent import CONSENT_DIR, ConsentError, ConsentStore, Revocation, consent_valid
from tests.helpers import RELEASE, consent_record

HEX = "0123456789abcdef"
SUBJECT = "A. Person"
OTHER = "cd" * 32  # a well-formed hash no record is filed under


def is_sha256(value: object) -> bool:
    """The test's own reading of "a release's sha256": 64 lower-case hex characters, and text."""
    return isinstance(value, str) and len(value) == 64 and all(c in HEX for c in value)


# ---- find: a record by the start of its hash -----------------------------------------------------

# Hashes that share their first 8, 10 or 12 characters, so a short prefix often names two of them.
hashes = st.builds(
    lambda head, mid: head + mid + "0" * 52,
    st.sampled_from(["abababab", "abababcd", "00000000"]),
    st.text(st.sampled_from("0a"), min_size=4, max_size=4),
)
dressed = st.sampled_from(
    [str, str.upper, lambda s: f"  {s}\n", lambda s: s + "g", lambda s: "0x" + s, lambda s: s[1:]]
)
queries = st.one_of(
    st.builds(lambda h, n, dress: dress(h[:n]), hashes, st.integers(0, 64), dressed),
    st.builds(lambda h, n: h[:n], hashes, st.sampled_from([7, 8, 9, 10, 12, 13, 64])),
    st.text(st.sampled_from(HEX + "AB g\n"), max_size=70),
    st.text(max_size=12),
)


@given(kept=st.lists(hashes, unique=True, max_size=6), query=queries, misfiled=st.booleans())
@example(kept=["abababab" + "0" * 56, "abababab" + "a" + "0" * 55], query="abababab", misfiled=False)
@example(kept=["abababab" + "0" * 56], query="ABABABAB", misfiled=True)
@example(kept=["abababab" + "0" * 56], query="abababa", misfiled=False)  # seven characters name nothing
def test_find_gives_a_record_only_when_one_release_has_the_prefix(kept: list[str], query: str, misfiled: bool) -> None:
    with tempfile.TemporaryDirectory(prefix="consent-prop-") as assets:
        store = ConsentStore(assets)
        records = {h: consent_record(release_sha256=h, subject=f"Person {n}") for n, h in enumerate(kept)}
        for record in records.values():
            store.create(record)
        if misfiled:  # a file that is no record, and a record filed under another release's hash: neither is found
            store.dir.mkdir(parents=True, exist_ok=True)
            (store.dir / f"{'abababab' + 'f' * 56}.json").write_text(consent_record().model_dump_json(), "utf-8")
            (store.dir / "abababab.json").write_text("{}", encoding="utf-8")
        asked = query.strip().lower()
        named = [h for h in kept if h.startswith(asked)] if 8 <= len(asked) <= 64 and set(asked) <= set(HEX) else []
        try:
            found = store.find(query)
        except ConsentError:
            assert len(named) != 1
            return
        assert len(named) == 1 and found == records[named[0]]


# ---- check_voice: a consented voice, from its voice.json source -----------------------------------

SIGNED_ON = date(2026, 1, 10)  # the day consent_record() signs its release
zones = st.sampled_from([UTC, timezone(timedelta(hours=14)), timezone(timedelta(hours=-12))])
moments = st.datetimes(datetime(2025, 12, 1), datetime(2027, 3, 1), timezones=zones)
all_uses = ("avatar", "video", "speech", "training")
# Most of the time the record's own release and one of its subject's names, so most examples reach a verdict and
# many of those allow the voice: "ok only if" says nothing about a check that is rarely ok. A refusal for anything
# else is the rule under test; the wrong releases include well-formed hashes one character, or all but the first
# eight, away from the record's.
releases = st.one_of(
    *[st.just(RELEASE)] * 4,
    st.sampled_from(
        [RELEASE.upper(), RELEASE[:-1], RELEASE + "\n", " " + RELEASE, RELEASE + "0", OTHER]
        + [RELEASE[:-1] + "a", "a" + RELEASE[1:], RELEASE[:8] + "0" * 56, RELEASE[:63] + "B"]
        + ["", None, 12, int("1" * 64), ["ab" * 32], "consent:" + RELEASE, RELEASE[:8]]
    ),
)
speakers = st.one_of(
    *[st.sampled_from([SUBJECT, f"  {SUBJECT}\t", "consent:" + RELEASE, " consent:" + RELEASE])] * 4,
    st.sampled_from(
        [SUBJECT.lower(), SUBJECT + "x", "A.Person", "Someone Else", "B. Collector", "consent:" + OTHER]
        + ["consent:" + RELEASE[:-1] + "a", "consent:" + RELEASE[:8], "consent:", "", "  ", None, 7]
    ),
)
records_ = st.fixed_dictionaries(
    {
        "voice": st.sampled_from([True, True, True, False]),
        "deliveries": st.lists(st.sampled_from(["neutral", "warm"]), min_size=1, unique=True),
        "uses": st.lists(st.sampled_from(all_uses), min_size=1, unique=True),
        "expires_on": st.none() | st.none() | st.dates(date(2026, 2, 1), date(2027, 2, 1)),
        "subject": st.sampled_from([SUBJECT, f" {SUBJECT} "]),
    }
)
revocations = st.none() | st.none() | st.dates(date(2026, 1, 10), date(2027, 2, 1))


@st.composite
def voice_checks(draw: st.DrawFn) -> tuple[dict, date | None, datetime]:
    """A record, the day its revocation takes effect (if it has one), and a moment to ask at: half the time within
    a day of one of the record's own days (signed, expiring, revoked), in a zone whose date may not be the UTC one."""
    fields = draw(records_)
    revoked_from = draw(revocations)
    edges = [day for day in (SIGNED_ON, fields["expires_on"], revoked_from) if day is not None]
    if draw(st.booleans()):
        return fields, revoked_from, draw(moments)
    edge = datetime.combine(draw(st.sampled_from(edges)), datetime.min.time(), tzinfo=UTC)
    off = draw(st.sampled_from([-86400, -3600, -1, 0, 1, 3600, 86399, 86400]))
    return fields, revoked_from, (edge + timedelta(seconds=off)).astimezone(draw(zones))


# Four times the profile's budget: an example is cheap, and about one in twenty is a voice that is allowed.
@settings(max_examples=settings().max_examples * 4)
@given(
    case=voice_checks(),
    release=releases,
    speaker=speakers,
    delivery=st.sampled_from(["neutral", "warm", "neutral", "warm", "bright", ""]),
    use=st.sampled_from([None, *all_uses]),
)
def test_check_voice_is_ok_only_for_the_records_own_release_and_speaker(
    case: tuple[dict, date | None, datetime],
    release: object,
    speaker: object,
    delivery: str,
    use: str | None,
) -> None:
    fields, revoked_from, at = case
    if not fields["voice"]:
        fields = fields | {"deliveries": [], "reference_recordings": []}
    with tempfile.TemporaryDirectory(prefix="consent-prop-") as assets:
        store = ConsentStore(assets)
        store.create(consent_record(**fields))
        if revoked_from is not None:
            store.revoke(RELEASE, Revocation(requested_on=revoked_from, effective_on=revoked_from, by="A. Person"))
        record = store.get(RELEASE)
        found = store.check_voice({"release_sha256": release, "speaker": speaker}, delivery=delivery, use=use, at=at)
    ok = not isinstance(found, str) and found.ok
    same_release = is_sha256(release) and release == RELEASE
    same_person = isinstance(speaker, str) and speaker.strip() in (SUBJECT, "consent:" + RELEASE)
    if not (same_release and same_person):
        assert isinstance(found, str)  # nothing to check: said in words, never a verdict
        return
    if not delivery:
        assert isinstance(found, str)  # a voice with no delivery is not checked as if it had one
        return
    # The record's own release and speaker: the answer is cortex's, for that use (or any use the record has).
    assert not isinstance(found, str)
    for_use = use or next(u for u in all_uses if u in fields["uses"])
    assert found == consent_valid(record, use=for_use, likeness="voice", at=at, delivery=delivery)
    # And said again without cortex: every one of these, or it is not ok.
    day = at.astimezone(UTC).date()
    covered = (
        fields["voice"]
        and delivery in fields["deliveries"]
        and (use is None or use in fields["uses"])
        and day >= SIGNED_ON
        and (fields["expires_on"] is None or day < fields["expires_on"])
        and (revoked_from is None or day < revoked_from)
    )
    assert ok == bool(covered)
    event("allowed" if ok else "refused by the record")


# ---- the store: creates and revocations in any order, against a model ------------------------------

POOL = ("ab" * 32, "ab" * 31 + "cd", "0" * 64)
SIGNED = date(2026, 1, 10)
days = st.dates(date(2026, 1, 1), date(2026, 3, 1))
names = st.sampled_from(["A. Person", "B. Collector", "  C. Other ", "x" * 120, "x" * 121])


class Consents(RuleBasedStateMachine):
    def __init__(self) -> None:
        super().__init__()
        self.assets = Path(tempfile.mkdtemp(prefix="consent-model-"))
        self.store = ConsentStore(self.assets)
        self.model: dict[str, dict] = {}  # release -> the record as first written, and its first revocation
        self.on_disk: dict[str, bytes] = {}

    def teardown(self) -> None:
        shutil.rmtree(self.assets, ignore_errors=True)

    def _file(self, release: str) -> Path:
        return self.assets / CONSENT_DIR / f"{release}.json"

    @rule(
        release=st.sampled_from(POOL),
        subject=st.sampled_from(["A. Person", "Another Person"]),
        wrong=st.sampled_from([None, None, None, "revoked", "delivery", "long name", "long notes"]),
    )
    def create(self, release: str, subject: str, wrong: str | None) -> None:
        over: dict = {"release_sha256": release, "subject": subject}
        if wrong == "revoked":
            over["revocation"] = Revocation(requested_on=SIGNED, effective_on=SIGNED, by="A. Person")
        elif wrong == "delivery":
            over["deliveries"] = ["neutral", "Warm"]
        elif wrong == "long name":
            over["subject"] = "x" * 121
        elif wrong == "long notes":
            over["notes"] = "x" * 2001
        record = consent_record(**over)
        if wrong is not None or release in self.model:  # a release has one record, written sound and unrevoked
            with pytest.raises(ConsentError):
                self.store.create(record)
            return
        self.store.create(record)
        self.model[release] = {"record": record, "revocation": None}
        self.on_disk[release] = self._file(release).read_bytes()

    @rule(release=st.sampled_from(POOL), requested=days, notice=st.integers(0, 30), by=names)
    def revoke(self, release: str, requested: date, notice: int, by: str) -> None:
        revocation = Revocation(requested_on=requested, effective_on=requested + timedelta(days=notice), by=by)
        kept = self.model.get(release)
        if kept is None:
            with pytest.raises(ConsentError):
                self.store.revoke(release, revocation)
            return
        if kept["revocation"] is not None:  # revoked already: the first revocation stands, and nothing is written
            assert self.store.revoke(release, revocation).revocation == kept["revocation"]
            assert self._file(release).read_bytes() == self.on_disk[release]
            return
        if len(by) > 120 or requested < SIGNED:
            with pytest.raises(ConsentError):
                self.store.revoke(release, revocation)
            return
        assert self.store.revoke(release, revocation).revocation == revocation
        kept["revocation"] = revocation
        self.on_disk[release] = self._file(release).read_bytes()

    @rule(release=st.sampled_from(["", "ab", "AB" * 32, "ab" * 32 + "\n", "../" + "ab" * 32, "ab" * 31 + "zz"]))
    def a_name_that_is_no_hash_is_refused(self, release: str) -> None:
        revocation = Revocation(requested_on=SIGNED, effective_on=SIGNED, by="A. Person")
        for ask in (lambda: self.store.get(release), lambda: self.store.revoke(release, revocation)):
            with pytest.raises(ConsentError):
                ask()

    @invariant()
    def the_store_holds_what_the_model_does(self) -> None:
        for release in POOL:
            found = self.store.get(release)
            kept = self.model.get(release)
            if kept is None:
                assert found is None
                with pytest.raises(ConsentError):
                    self.store.find(release)
                continue
            assert found.revocation == kept["revocation"]
            assert found.model_dump(exclude={"revocation"}) == kept["record"].model_dump(exclude={"revocation"})
            assert self.store.find(release) == found
            assert self._file(release).read_bytes() == self.on_disk[release]  # a refused change wrote nothing
        records, broken = self.store.all()
        assert sorted(r.release_sha256 for r in records) == sorted(self.model) and broken == {}
        folder = self.assets / CONSENT_DIR
        left = {p.name for p in folder.iterdir()} if folder.is_dir() else set()
        assert left - {".lock"} == {f"{release}.json" for release in self.model}  # no part-written file is left


def test_no_order_of_creates_and_revocations_breaks_the_store() -> None:
    # Half the profile's budget, each example a run of steps: `deep` deepens it as it does the others.
    budget = settings(max_examples=max(50, settings().max_examples // 2), stateful_step_count=30, deadline=None)
    run_state_machine_as_test(Consents, settings=budget)
