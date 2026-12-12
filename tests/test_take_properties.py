"""Property tests for take files (#291): what is rendered reads back as the same take, and a file that is not a
take is refused as one (:class:`TakeError`), whatever its bytes.

The example tests (``test_take.py``, ``test_engine.py``) pin the cases someone thought of; these generate the rest.
"""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from hypothesis import example, given
from hypothesis import strategies as st

from argus_mask.models import Frame, StreamEnd, StreamHeader
from argus_mask.take import TakeError, line, read_take, render_take

texts = st.text(max_size=20)
whole = st.integers(min_value=0, max_value=2**40)
# Finite only: JSON has no NaN or infinity, and NaN is not equal to itself, so such a frame cannot compare equal.
finite = st.floats(allow_nan=False, allow_infinity=False, width=32)

headers = st.builds(
    StreamHeader,
    face_id=texts,
    session_id=texts,
    fps=st.integers(1, 120),
    seed=st.integers(),
    blendshapes=st.lists(texts, max_size=6),
    audio=st.fixed_dictionaries(
        {
            "sample_rate": st.integers(8000, 192000),
            "channels": st.integers(1, 8),
            "format": st.sampled_from(["f32le", "s16le"]),
        }
    ),
    driver=st.fixed_dictionaries({"name": texts, "model": st.none() | texts}),
    disclosure=st.none() | texts,
)
cues = st.fixed_dictionaries(
    {"stress": st.floats(0.0, 1.0), "phrase": st.sampled_from([None, "start", "end"])},
)
frames = st.builds(
    Frame,
    seq=whole,
    t_ms=whole,
    weights=st.lists(finite, max_size=8),
    head=st.fixed_dictionaries({"yaw": finite, "pitch": finite, "roll": finite}),
    cue=st.none() | cues,
)
ends = st.builds(StreamEnd, frames=whole, duration_ms=whole)


def _read(data: bytes) -> tuple[StreamHeader, list[Frame], StreamEnd | None]:
    with tempfile.TemporaryDirectory(prefix="take-prop-") as folder:
        path = Path(folder) / "take.ndjson"
        path.write_bytes(data)
        return read_take(path)


@given(header=headers, frames=st.lists(frames, max_size=6), end=ends)
def test_a_rendered_take_reads_back_as_itself(header: StreamHeader, frames: list[Frame], end: StreamEnd) -> None:
    text = render_take(header, frames, end)
    assert _read(text.encode("utf-8")) == (header, frames, end)
    # One message a line, and nothing else: a text field's own line break never splits its message.
    assert len(text.splitlines()) == len(frames) + 2 and text.endswith("\n")


@given(header=headers, frames=st.lists(frames, max_size=6), end=ends, cut=st.integers(0, 7))
def test_a_take_cut_short_reads_as_what_was_written_or_is_refused(
    header: StreamHeader, frames: list[Frame], end: StreamEnd, cut: int
) -> None:
    """A recording that stopped early (whole lines only) is the frames so far with no end, never something else."""
    lines = render_take(header, frames, end).splitlines()
    kept = lines[: min(cut, len(lines))]
    data = "".join(part + "\n" for part in kept).encode("utf-8")
    if not kept:
        try:
            _read(data)
        except TakeError:
            return
        raise AssertionError("a file with no header read as a take")
    got = _read(data)
    assert got == (header, frames[: len(kept) - 1], end if len(kept) == len(lines) else None)


# A line of a take, a line that is JSON but no message, and bytes that are neither: together they reach every
# branch of the reader far more often than bytes alone would.
json_values = st.recursive(
    st.none() | st.booleans() | st.integers() | st.floats() | texts,
    lambda inner: st.lists(inner, max_size=3) | st.dictionaries(texts, inner, max_size=3),
    max_leaves=8,
)
messages = st.one_of(headers, frames, ends).map(line)
loose = st.dictionaries(
    st.sampled_from(["type", "seq", "t_ms", "weights", "frames", "duration_ms", "mask_version", "cue"]) | texts,
    st.sampled_from(["header", "frame", "end"]) | json_values,
    max_size=5,
).map(json.dumps)
a_line = st.one_of(
    messages.map(str.encode),
    loose.map(str.encode),
    json_values.map(json.dumps).map(str.encode),
    st.binary(max_size=40),
    st.sampled_from([b"", b" ", b"\xff\xfe", b"\xef\xbb\xbf", b"[" * 2000, b"1" * 5000, b'{"type":"frame"}']),
)
files = st.one_of(
    st.binary(max_size=200),
    st.lists(a_line, max_size=8).map(b"\n".join),
    st.lists(a_line, max_size=8).map(b"\r\n".join),
)


@given(data=files)
# Found by this test, and pinned: a file that is not UTF-8 text is now refused as a take is, with a TakeError.
@example(data=b"\xff")
@example(data=b'{"type":"header"}\n\xc3\x28')
@example(data=b"[" * 100_000)  # nesting deep enough to exhaust the stack
@example(data=b"1" * 5000)  # an integer past the digit limit
def test_a_file_that_is_not_a_take_is_refused_as_one(data: bytes) -> None:
    try:
        header, frames, end = _read(data)
    except TakeError:
        return
    assert isinstance(header, StreamHeader)
    assert all(isinstance(frame, Frame) for frame in frames)
    assert end is None or isinstance(end, StreamEnd)
    # What reads, renders to text that reads as the same text again: the reader took nothing the writer would not
    # write. Compared as text, since a line may hold NaN, which is not equal to itself.
    if end is not None:
        text = render_take(header, frames, end)
        assert render_take(*_read(text.encode("utf-8"))) == text


@given(
    header=headers,
    frames=st.lists(frames, max_size=4),
    end=ends,
    extra=st.one_of(headers, frames, ends),
    where=st.integers(0, 6),
)
def test_a_message_out_of_place_is_refused(
    header: StreamHeader, frames: list[Frame], end: StreamEnd, extra: StreamHeader | Frame | StreamEnd, where: int
) -> None:
    """One header, first; then frames; then one end, last. A line put in anywhere that breaks that is refused."""
    lines = render_take(header, frames, end).splitlines()
    at = min(where, len(lines))
    in_order = isinstance(extra, Frame) and 1 <= at <= len(lines) - 1
    data = "\n".join([*lines[:at], line(extra), *lines[at:]]).encode("utf-8")
    try:
        got = _read(data)
    except TakeError:
        assert not in_order
        return
    assert in_order and got == (header, [*frames[: at - 1], extra, *frames[at - 1 :]], end)
