"""Which text of an OpenAI response is the answer. One response can hold several message items, each marked
`commentary` (a note on the way) or `final_answer`, or not marked. LiteLLM joins them into one text with nothing
between them and drops the marks, so they are read here, where the items are still apart:

- Commentary is left out when the `final_answer` comes next, or came before it.
- Other commentary is kept: it is the note before a tool call, or all the model said.
- Items that are kept stand apart by a blank line.
"""

from __future__ import annotations

from typing import Any, TypedDict, cast

from ops_service_kit.logging import get_logger

log = get_logger("ops_models.answer_items")

APART = "\n\n"
COMMENTARY = "commentary"
FINAL = "final_answer"
UNMARKED = "none"
CALL = "call"


class Item(TypedDict, total=False):
    """What is read here of an output item that comes as a dict."""

    type: str
    phase: str | None
    content: list[Any]
    text: str


class Event(TypedDict, total=False):
    """What is read here of one event of a streamed response."""

    type: object
    item: object
    output_index: int | None
    delta: str | None


class SentWith(TypedDict, total=False):
    """What is read here of the metadata a call was sent with."""

    ops_call: str


def _of(item: Any, name: str) -> Any:
    return cast(Item, item).get(name) if isinstance(item, dict) else getattr(item, name, None)


def _kind(event: Event) -> str:
    kind = event.get("type")
    return str(getattr(kind, "value", kind))


def _mark(item: Any) -> str | None:
    """What an output item is to the answer: a message's own mark, a call, or None for anything else."""
    kind = _of(item, "type")
    if kind == "message":
        return str(_of(item, "phase") or UNMARKED)
    return CALL if kind in ("function_call", "custom_tool_call") else None


def _log_items(marks: list[str]) -> None:
    if len(marks) > 1:
        # The marks only, never the text.
        log.info("models.answer_in_several_items", phases=[m[:20] for m in marks])


def answer_of(output: list[Any]) -> list[Any]:
    """The output items of a whole response, without the messages that are not its answer."""
    marks = [_mark(item) for item in output]
    _log_items([m for m in marks if m not in (None, CALL)])  # pyright: ignore[reportArgumentType]
    left_out: set[int] = set()
    notes: set[int] = set()
    for at, mark in enumerate([*marks, CALL]):  # the end lets a note go as a call does
        if mark == COMMENTARY:
            notes.add(at)
        elif mark is not None:
            if FINAL in marks[: at + 1]:
                left_out |= notes
            notes = set()
    kept: list[Any] = []
    said = False
    for at, item in enumerate(output):
        if at in left_out:
            continue
        message = marks[at] not in (None, CALL)
        kept.append(_apart(item) if message and said else item)
        said = said or message
    return kept


def _apart(item: Any) -> Any:
    """A copy of a message whose text starts with a blank line."""
    content = cast(list[Any], _of(item, "content") or [])
    if not content or not isinstance(_of(content[0], "text"), str):
        return item
    if isinstance(item, dict):
        said = cast(Item, item)
        return {**said, "content": [{**content[0], "text": APART + content[0]["text"]}, *content[1:]]}
    copy = item.model_copy(deep=True)
    copy.content[0].text = APART + copy.content[0].text
    return copy


class AnswerText:
    """The same choice for a response read event by event. Commentary is held back until the response shows what
    follows it."""

    def __init__(self) -> None:
        self._marks: dict[int, str] = {}
        self._held: list[tuple[int, str]] = []
        self._left_out: list[str] = []
        self._last: int | None = None

    @property
    def unshown(self) -> str:
        """What the model wrote so far that `shown` never gave: commentary left out, or still held. The provider bills
        it as it does the answer."""
        return "".join([*self._left_out, *(text for _, text in self._held)])

    def shown(self, event: Event) -> str | None:
        """The text to show for `event`: a text event's own, or held commentary that turns out to be kept. None when
        it shows none."""
        kind, at = _kind(event), int(event.get("output_index") or 0)
        if kind == "response.output_item.added" and (mark := _mark(event.get("item"))):
            if mark != CALL:
                self._marks[at] = mark
            return None if mark == COMMENTARY else self._release()
        if kind == "response.output_text.delta":
            text = str(event.get("delta") or "")
            if self._marks.get(at) == COMMENTARY:
                self._held.append((at, text))
                return None
            return self._set_apart(at, text)
        if kind in ("response.completed", "response.incomplete"):
            _log_items([*self._marks.values()])
            return self._release()
        return None

    def _release(self) -> str | None:
        held, self._held = self._held, []
        if FINAL in self._marks.values():
            self._left_out += [text for _, text in held]
            return None
        return "".join(self._set_apart(at, text) for at, text in held) or None

    def _set_apart(self, at: int, text: str) -> str:
        first = self._last is None or self._last == at
        self._last = at
        return text if first else APART + text


# What reads each streamed call's answer, by the call's own id: put here when LiteLLM opens the stream, taken by the
# call that opened it (`LiteLLMProvider.stream`).
READERS: dict[str, AnswerText] = {}


def read_answers_by_item() -> None:
    """Has LiteLLM's translation of an OpenAI response keep only its answer."""
    # Imported here: importing the app does not pay LiteLLM's import.
    from litellm.completion_extras import responses_api_bridge  # noqa: PLC0415
    from litellm.completion_extras.litellm_responses_transformation.transformation import (  # noqa: PLC0415
        LiteLLMResponsesTransformationHandler,
        OpenAiResponsesToChatCompletionStreamIterator,
    )
    from litellm.types.utils import (  # noqa: PLC0415  # pyright: ignore[reportMissingTypeStubs]
        Delta,
        ModelResponseStream,
        StreamingChoices,
    )

    def words(text: str) -> ModelResponseStream:
        return ModelResponseStream(choices=[StreamingChoices(index=0, delta=Delta(content=text), finish_reason=None)])

    class _Stream(OpenAiResponsesToChatCompletionStreamIterator):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            super().__init__(*args, **kwargs)
            self.reader = AnswerText()
            self._next: list[Any] = []

        async def __anext__(self) -> Any:
            return self._next.pop(0) if self._next else await super().__anext__()

        def chunk_parser(self, chunk: Any) -> Any:
            event = cast(Event, chunk)
            shown = self.reader.shown(event)
            if _kind(event) == "response.output_text.delta":
                return super().chunk_parser({**chunk, "delta": shown or ""})
            if _kind(event) == "response.output_item.done" and _mark(event.get("item")) == COMMENTARY:
                # With an answer form asked for, LiteLLM drops all text after the first finished message.
                return self._with_stream_scoped_id(words(""))
            translated = super().chunk_parser(chunk)
            if shown is None:
                return translated
            # Held commentary goes out before the event that let it go: a tool call, or the end.
            self._next.append(translated)
            return self._with_stream_scoped_id(words(shown))

    class _Handler(LiteLLMResponsesTransformationHandler):
        def transform_response(self, model: str, raw_response: Any, *args: Any, **kwargs: Any) -> Any:
            if output := getattr(raw_response, "output", None):
                raw_response = raw_response.model_copy(update={"output": answer_of([*output])})
            whole = cast(Any, super())
            return whole.transform_response(model, raw_response, *args, **kwargs)

        def get_model_response_iterator(
            self,
            streaming_response: Any,
            sync_stream: bool,
            json_mode: bool | None = False,
            structured_output: bool = False,
        ) -> Any:
            stream = _Stream(streaming_response, sync_stream, json_mode, structured_output=structured_output)
            # The metadata the call was sent with, which holds its id.
            sent_with = cast(SentWith, getattr(streaming_response, "litellm_metadata", None) or {})
            if call := sent_with.get("ops_call"):
                READERS[str(call)] = stream.reader
            return stream

    responses_api_bridge.transformation_handler = _Handler()
