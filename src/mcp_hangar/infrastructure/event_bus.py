"""Event bus for publish/subscribe pattern.

The event bus allows decoupled communication between components via domain events.
Supports optional event persistence via IEventStore.
"""

import threading
from collections.abc import Callable
from typing import Any, Final

from mcp_hangar.domain.contracts.dispatch_checkpoint import IDispatchCheckpoint
from mcp_hangar.domain.contracts.event_bus import HandlerKind, IEventBus
from mcp_hangar.domain.contracts.event_store import AppendResult, ConcurrencyError, IEventStore, NullEventStore
from mcp_hangar.domain.contracts.hook_subscriber import IHookSubscriber
from mcp_hangar.domain.events import DomainEvent
from mcp_hangar.domain.value_objects.hook import Hook, HookPhase
from mcp_hangar.errors import bounded_error_type
from mcp_hangar.lock_hierarchy import LockLevel, TrackedLock
from mcp_hangar.logging_config import get_logger
from mcp_hangar.metrics import record_error
from mcp_hangar.observability.conventions import EventDelivery
from mcp_hangar.observability.tracing import (
    get_tracer,
    new_trace_linked_to,
    record_event_handled,
    record_handled_failure,
)
from mcp_hangar.stream_ids import stream_id_for, stream_id_for_event

logger = get_logger(__name__)

#: `expected_version` meaning "append after whatever is already there".
#:
#: Distinct from -1, which claims the stream does not exist yet and is a real
#: assertion the store will reject if it is wrong. A caller with no version to
#: assert needs a way to say so; without one it would have to invent -1 and get
#: a ConcurrencyError on its second write to the same aggregate.
APPEND_AT_END: Final = -2

#: How many events one startup sweep delivers.
_SWEEP_LIMIT: Final = 10_000


class EventHandler:
    """Base class for event handlers."""

    def handle(self, event: DomainEvent) -> None:
        """Handle a domain event."""
        raise NotImplementedError


def _reports_positions(store: IEventStore) -> bool:
    """Whether the store's `append_with_positions` is the one that goes with its appends.

    A subclass that overrides `append` or `append_at_end` and not
    `append_with_positions` (a test double that fails its appends, a store
    that adds a step to every write) would be bypassed if the bus called the
    inherited method. It gets `append` and `append_at_end`, as before, and
    the tail re-read for the mark.
    """

    def owner(name: str) -> type | None:
        return next((cls for cls in type(store).__mro__ if name in vars(cls)), None)

    with_positions = owner("append_with_positions")
    if with_positions is None:
        return False
    return all(
        (own := owner(name)) is not None and issubclass(with_positions, own) for name in ("append", "append_at_end")
    )


class EventBus(IEventBus):
    """
    Thread-safe event bus for publishing and subscribing to domain events.

    Supports multiple subscribers per event type.
    Handlers are called synchronously in order of subscription.
    Optionally persists events via IEventStore before publishing.
    """

    def __init__(
        self,
        event_store: IEventStore | None = None,
        dispatch_checkpoint: IDispatchCheckpoint | None = None,
    ):
        """Initialize event bus.

        Args:
            event_store: Optional event store for persistence.
                If None, events are not persisted.
            dispatch_checkpoint: Optional delivery high-water mark. Without one
                the bus behaves exactly as before -- append, deliver, forget --
                which is at-most-once across a crash.
        """
        # (handler, kind). The kind decides whether a handler runs on events
        # this instance did not produce -- see `HandlerKind`.
        self._handlers: dict[type[DomainEvent], list[tuple[Callable[[DomainEvent], None], HandlerKind]]] = {}
        # Lock hierarchy level: EVENT_BUS (20)
        # Safe to acquire after: PROVIDER, PROVIDER_GROUP
        # Safe to acquire before: EVENT_STORE, REPOSITORY, STDIO_CLIENT
        # Note: Handlers are called OUTSIDE this lock to avoid blocking
        self._lock = TrackedLock(LockLevel.EVENT_BUS, "EventBus", reentrant=False)
        self._event_store = event_store or NullEventStore()
        self._dispatch_checkpoint = dispatch_checkpoint
        # The batches this process is appending or delivering, which the
        # dispatch mark must not pass (#2357). A leaf lock: nothing is called
        # while it is held. `_appending` maps a batch to the highest position
        # known when it started, which its own positions will be above;
        # `_delivering` maps a batch to its lowest position.
        self._in_flight_lock = threading.Lock()
        self._next_batch = 0
        self._appending: dict[int, int] = {}
        self._delivering: dict[int, int] = {}
        self._highest_known = 0
        self._delivered_to = 0
        # A previous run's undelivered rows, found before this bus's first
        # append, cap the mark until the startup sweep has delivered them.
        self._leftovers_lock = threading.Lock()
        self._leftovers_checked = False
        self._sweep_hold: int | None = None
        self._hook_subscribers: list[IHookSubscriber] = []
        self._hook_sequence: int = 0

    @property
    def event_store(self) -> IEventStore:
        """Get the event store instance."""
        return self._event_store

    def set_event_store(self, event_store: IEventStore) -> None:
        """Set the event store (for late binding during bootstrap).

        Args:
            event_store: Event store implementation.
        """
        self._event_store = event_store
        self._leftovers_checked = False
        logger.info("event_store_configured", store_type=type(event_store).__name__)

    def set_dispatch_checkpoint(self, checkpoint: IDispatchCheckpoint) -> None:
        """Set the delivery high-water mark (late binding during bootstrap).

        Args:
            checkpoint: Durability-matched checkpoint for this bus's store.
        """
        self._dispatch_checkpoint = checkpoint
        self._leftovers_checked = False
        logger.info("dispatch_checkpoint_configured", checkpoint_type=type(checkpoint).__name__)

    def subscribe(
        self,
        event_type: type[DomainEvent],
        handler: Callable[[DomainEvent], None],
        *,
        kind: HandlerKind,
    ) -> None:
        """
        Subscribe to a specific event type.

        Args:
            event_type: The type of event to subscribe to
            handler: Callable that takes the event as parameter
            kind: Whether this keeps a local view (`PROJECTION`, runs for every
                event including a peer's) or acts on the world (`EFFECT`, runs
                only for events this instance produced). Required, and
                keyword-only: there is no default that is right for both, and
                both wrong answers are silent.
        """
        with self._lock:
            if event_type not in self._handlers:
                self._handlers[event_type] = []
            self._handlers[event_type].append((handler, kind))

        logger.debug(f"Subscribed {kind.value} handler to {event_type.__name__}")

    def subscribe_to_all(self, handler: Callable[[DomainEvent], None], *, kind: HandlerKind) -> None:
        """
        Subscribe to all event types.

        Args:
            handler: Callable that takes any event as parameter
            kind: See `subscribe`. A handler that sees every event is the one
                most likely to be an effect -- logging, metrics, alerting and
                audit all live here -- and the one where getting it wrong
                multiplies by the number of replicas.
        """
        with self._lock:
            if DomainEvent not in self._handlers:
                self._handlers[DomainEvent] = []
            self._handlers[DomainEvent].append((handler, kind))

        logger.debug("Subscribed handler to all events", kind=kind.value)

    def unsubscribe_from_all(self, handler: Callable[[DomainEvent], None]) -> None:
        """Unsubscribe a handler that was registered via subscribe_to_all.

        Silently ignores handlers that are not currently registered.

        Args:
            handler: The handler to remove.
        """
        with self._lock:
            registered = self._handlers.get(DomainEvent, [])
            # Matched on the handler alone: a caller unsubscribing does not
            # know, and should not have to repeat, which kind it registered
            # under. Compared with `==` rather than `is`, because
            # `obj.method` builds a fresh bound method each time it is
            # evaluated -- `subscribe_to_all(x.handle)` followed by
            # `unsubscribe_from_all(x.handle)` passes two objects that are equal
            # and not identical, and `list.remove` used to get that right.
            self._handlers[DomainEvent] = [entry for entry in registered if entry[0] != handler]

    def unsubscribe(self, event_type: type[DomainEvent], handler: Callable[[DomainEvent], None]) -> None:
        """
        Unsubscribe a handler from an event type.

        Args:
            event_type: The type of event
            handler: The handler to remove
        """
        with self._lock:
            registered = self._handlers.get(event_type)
            if registered is None:
                return
            for index, (registered_handler, _kind) in enumerate(registered):
                if registered_handler == handler:
                    del registered[index]
                    return
            # Preserves the old behaviour of `list.remove` on a missing handler.
            raise ValueError(f"handler is not subscribed to {event_type.__name__}")

    def subscribe_hooks(self, subscriber: IHookSubscriber) -> None:
        """Register a hook subscriber for phase-wrapped event delivery.

        Hook subscribers receive Hook objects (event + phase) in parallel
        with the existing flat-event path. This is the forward-looking API;
        flat-event subscribers will be deprecated over time.

        Args:
            subscriber: Hook subscriber to register.
        """
        with self._lock:
            self._hook_subscribers.append(subscriber)
        logger.debug("hook_subscriber_registered", subscriber=type(subscriber).__name__)

    def unsubscribe_hooks(self, subscriber: IHookSubscriber) -> None:
        """Remove a hook subscriber. Silently ignores unregistered subscribers.

        Args:
            subscriber: Hook subscriber to remove.
        """
        with self._lock:
            try:
                self._hook_subscribers.remove(subscriber)
            except ValueError:
                pass

    def _resolve_handlers(
        self, event_class: type[DomainEvent]
    ) -> list[tuple[Callable[[DomainEvent], None], HandlerKind]]:
        """Handlers for an event class and every event class it inherits from.

        Dispatch used to key on the exact class, which quietly dropped an entire
        family of events: the fifteen deprecated `Provider*` aliases each
        subclass their `McpServer*` counterpart, and every handler in the system
        is registered against the modern class. Publishing a `ProviderStarted`
        therefore reached *zero* handlers -- no error, no warning, just a
        `handlers_count=0` debug line. Replaying an event store written before
        the rename (v1.0.1 and earlier) hit exactly that path.

        Walking the MRO also subsumes the separate `DomainEvent` lookup that
        `subscribe_to_all` relies on, since `DomainEvent` is in every event's
        MRO. It stays last in the returned order, as before, so subscribe-to-all
        handlers keep running after the specific ones.

        A handler registered against two classes in the same MRO is delivered
        once. Registering the same handler twice against one class still
        delivers twice, which is what it did before.

        Caller holds `self._lock`.
        """
        handlers: list[tuple[Callable[[DomainEvent], None], HandlerKind]] = []
        seen: set[int] = set()
        for cls in event_class.__mro__:
            if cls is DomainEvent or not issubclass(cls, DomainEvent):
                continue
            bucket = self._handlers.get(cls, [])
            handlers.extend(entry for entry in bucket if id(entry[0]) not in seen)
            seen.update(id(entry[0]) for entry in bucket)
        handlers.extend(entry for entry in self._handlers.get(DomainEvent, []) if id(entry[0]) not in seen)
        return handlers

    def publish(self, event: DomainEvent) -> None:
        """
        Publish an event: persist it when it belongs to a stream, then deliver.

        Which stream is derived from the event itself, not chosen by the caller.
        An event naming an aggregate -- `mcp_server_id`, `group_id` -- is that
        aggregate's history and is appended to its stream; an event naming none
        has nowhere to go and is delivered only.

        This used to say "does NOT persist events; use publish_to_stream()",
        and that sentence was the whole defect. Two methods, one of which
        quietly dropped the record, and 34 call sites against 10: registering a
        server -- the single most audit-relevant thing this system does -- was
        published here and never written down. `McpServerUpdated` landed in the
        stream while `McpServerRegistered` did not, so an aggregate's history
        began with its first edit (#772).

        Persistence failure does not stop delivery; that contract is unchanged
        and documented on `publish_to_stream`.

        Args:
            event: The domain event to publish

        Raises:
            TypeError: If given something that is not a DomainEvent.
            ConcurrencyError: If the stream moved under an explicit expected
                version. Not reachable from here, which appends at the end.
        """
        if not isinstance(event, DomainEvent):
            # Fail loudly. `publish([event])` used to be accepted: the list
            # reached every subscribe-to-all handler as a `list` object -- where
            # each one's isinstance checks quietly matched nothing -- while
            # anything subscribed to the event's own type got nothing at all.
            # A publish that silently delivers to no one is worse than a crash.
            raise TypeError(
                f"publish() takes a single DomainEvent, got {type(event).__name__}. "
                "To publish several, call publish() for each."
            )

        stream_id = stream_id_for_event(event)
        if stream_id is None:
            self._deliver(event)
            return
        # APPEND_AT_END, explicitly: `publish_to_stream` defaults to -1, which
        # claims the stream does not exist yet. A single publisher has no
        # version to assert -- it holds one event, not an aggregate's history --
        # and taking the default would raise ConcurrencyError on the second
        # event ever written about the same server.
        self.publish_to_stream(stream_id, [event], APPEND_AT_END)

    def publish_local(self, event: DomainEvent) -> None:
        """Deliver an event about **this replica's own** state, and keep no record of it.

        For a fact that is true of this process rather than of the aggregate
        it names: which members this pod is routing to, and whether this pod's
        circuit breaker is open. Three replicas serving one group have three
        rotations and three breakers (#1358), so "the circuit opened" is not a
        statement about the group, and the group's stream is not where it
        belongs. `application.group_events` decides which events these are and
        is the only caller.

        This is not the `publish`-that-forgets that #772 deleted, and the
        difference is the whole reason it may exist. That one was a second
        general-purpose door: two methods for the same events, one of which
        silently kept no record, and 34 call sites took the forgetful one. This
        one is for a class of event that has no record to keep, it says so in
        its name, and a test pins which events reach it. An event published
        here is delivered exactly as `publish` delivers it -- every handler
        this replica registered, effects included -- so nothing that listens
        today hears less.

        Not appending them is also what keeps a peer from applying another
        replica's breaker transitions by construction: the tailer can only
        deliver what is in the log.

        Args:
            event: The domain event to deliver here and nowhere else.

        Raises:
            TypeError: If given something that is not a DomainEvent.
        """
        if not isinstance(event, DomainEvent):
            # As `publish` does, and for the same reason: a delivery to no one
            # is worse than a crash.
            raise TypeError(
                f"publish_local() takes a single DomainEvent, got {type(event).__name__}. "
                "To publish several, call publish_local() for each."
            )
        self._deliver(event)

    def deliver_tailed(self, event: DomainEvent, origin: str | None = None) -> None:
        """Hand an event this instance did **not** produce to its projections.

        The entry point for the tailer. Only `PROJECTION` handlers run: an
        effect belongs to the replica that produced the event, so running
        effects here is how three replicas send three copies of every audit
        record to the SIEM.

        Emphatically not `publish`: this event came *out* of the log. Publishing
        it would append it again, on every replica, and each copy would be
        tailed in turn.

        Args:
            event: An event read from the shared log, produced elsewhere.
            origin: The `traceparent` stored with it, if any. The delivery span
                links to it and is never its child: the cause is on another
                instance (ADR-029 s2). It has no other effect.
        """
        self._deliver(event, mode=EventDelivery.TAILED, origin=origin)

    def _deliver(self, event: DomainEvent, *, mode: str = EventDelivery.LIVE, origin: str | None = None) -> None:
        """Hand an event to its handlers. No persistence, no stream.

        Split out of `publish` so that `publish_to_stream` can deliver without
        going back through `publish` -- which now routes into
        `publish_to_stream`, so the old arrangement would recurse until the
        stack ran out, and the failure path would do it while the store was
        already broken.

        Args:
            event: The event to hand over.
            mode: How the event reached this bus (`EventDelivery.LIVE`,
                `TAILED` or `RECOVERED`). A tailed event was read from the
                shared log rather than produced here and reaches projections only.
            origin: For a tailed event, the `traceparent` its span links to.
        """
        event_type_name = event.__class__.__name__
        tailed = mode == EventDelivery.TAILED
        with self._lock:
            resolved = self._resolve_handlers(type(event))
        handlers = [(handler, kind) for handler, kind in resolved if not tailed or kind is HandlerKind.PROJECTION]

        tracer = get_tracer(__name__)
        # A tailed event starts its own trace, whatever this thread has open.
        trace_start = new_trace_linked_to(origin) if tailed else {}
        with tracer.start_as_current_span(f"event.publish.{event_type_name}", **trace_start) as evt_span:
            evt_span.set_attribute("event.type", event_type_name)
            evt_span.set_attribute("event.handlers_count", len(handlers))
            # Bounded: an id and a minted instance name, never the payload.
            evt_span.set_attribute(EventDelivery.EVENT_ID, bounded_error_type(event.event_id))
            evt_span.set_attribute(EventDelivery.PRODUCER, bounded_error_type(event.produced_by))
            evt_span.set_attribute(EventDelivery.MODE, mode)

            logger.debug(
                "event_publishing",
                event_type=event_type_name,
                handlers_count=len(handlers),
            )

            # Call handlers outside the lock
            for handler, kind in handlers:
                try:
                    handler(event)
                except Exception as e:  # noqa: BLE001 -- fault-barrier: handler errors must not break other handlers
                    # Counted, not only logged. The barrier is right -- one bad
                    # handler must not stop the others -- but until now the only
                    # trace of a swallowed failure was a log line, so an audit
                    # handler that threw on every event looked exactly like one
                    # that was working. A counter puts it on the dashboard the
                    # team already watches.
                    record_error("event_handler", type(e).__name__)
                    logger.exception(
                        "event_handler_error",
                        event_type=event_type_name,
                        handler=getattr(handler, "__qualname__", repr(handler)),
                        error=str(e),
                    )
                    record_handled_failure(evt_span, e)
                    record_event_handled(evt_span, handler, kind.value, e)
                else:
                    record_event_handled(evt_span, handler, kind.value)

            # Hook fan-out: deliver phase-wrapped event to hook subscribers.
            # Default phase is OBSERVE for events published via the flat API;
            # phase-specific emission will be added when interceptor pipeline
            # code lands (issue #121).
            self._publish_hook(event, HookPhase.OBSERVE, evt_span)

    def _append_failed(self, stream_id: str, events: list[DomainEvent], span: Any, error: Exception) -> None:
        """Say loudly that a batch the store did not take has no record; `publish_to_stream` still delivers it.

        Called from an `except` block, inside the `event_store.append` span,
        when persistence failed for an infrastructure reason: disk full,
        database locked, backend gone. For a
        batch appended at the end, it is also called when a store that cannot do
        that atomically lost the race on every retry. Delivering nothing here
        would be the worse failure. Metrics, audit, security and enforcement
        handlers all run off this path, so a store outage would silently switch
        off enforcement while the gateway kept serving traffic. Before
        persistence those handlers ran without any store at all, and losing
        them is a regression persistence must not cause.

        So: deliver, and say loudly that the record is missing. The events are
        gone from the log for good. There is no retry queue in front of a store
        that just failed. The delivery itself runs after the append span ends,
        so the append's duration is the store's alone and the delivery is its
        sibling, as it is on success (#1280).
        """
        logger.error(
            "event_persistence_failed",
            stream_id=stream_id,
            events_count=len(events),
            error=str(error),
            detail="events delivered to handlers but NOT persisted; the audit log has a hole here",
            exc_info=True,
        )
        record_handled_failure(span, error)
        span.set_attribute(EventDelivery.APPEND_OUTCOME, EventDelivery.FAILED)

    def publish_to_stream(
        self,
        stream_id: str,
        events: list[DomainEvent],
        expected_version: int = -1,
    ) -> int:
        """
        Persist events to a stream and then publish to handlers.

        This method provides full Event Sourcing support:
        1. Persists events to the event store (with optimistic concurrency)
        2. Publishes events to subscribed handlers

        Args:
            stream_id: Stream identifier (e.g., "mcp_server:math")
            events: List of events to persist and publish
            expected_version: Expected stream version for concurrency check.
                Use -1 for new streams, or `APPEND_AT_END` to claim none.

        Returns:
            New stream version after append, or `expected_version` unchanged
            when the store did not take the batch.

        Raises:
            ConcurrencyError: If the stream moved under an explicit expected
                version. Never for `APPEND_AT_END`, which claims nothing that
                could conflict.
        """
        if not events:
            return expected_version

        at_end = expected_version == APPEND_AT_END
        # Registered before the append, so a batch that is slow to append is
        # already holding the mark back when a later one finishes first.
        batch = None
        if self._tracks_dispatch():
            self._hold_for_leftovers()
            batch = self._begin_batch()
        positions: tuple[int, ...] | None = None
        tracer = get_tracer(__name__)
        with tracer.start_as_current_span("event_store.append") as store_span:
            store_span.set_attribute("event_store.stream_id", stream_id)
            store_span.set_attribute("event_store.events_count", len(events))
            store_span.set_attribute("event_store.expected_version", expected_version)

            appended = False
            try:
                if at_end:
                    # No optimistic-concurrency claim: the caller is appending to
                    # whatever is there. Aggregates do not carry a stream version
                    # yet. Their state comes from the config repository, not from
                    # replay, so there is no version they could check against. Real
                    # concurrency control arrives with rehydration, and the callers
                    # that want it pass a version explicitly, as they do today.
                    #
                    # The store picks the version inside the write. This used to
                    # read the version here and then append at it, in two steps.
                    # A writer in between (a concurrent call, the health or gc
                    # worker, another replica) made the append fail with
                    # ConcurrencyError. The batch was then neither stored nor
                    # delivered.
                    result = self._append(stream_id, events, None, batch is not None)
                else:
                    result = self._append(stream_id, events, expected_version, batch is not None)
                new_version, positions = result.version, result.positions
            except ConcurrencyError as e:
                self._end_append(batch, None)
                if not at_end:
                    # A genuine conflict is the caller's business, not something to
                    # paper over: someone else wrote where this caller expected to.
                    store_span.set_attribute(EventDelivery.APPEND_OUTCOME, EventDelivery.CONFLICT)
                    raise
                # Only a store that cannot append at the end atomically, and lost
                # the race on every retry, gets here. The batch claimed nothing,
                # so this is not a conflict to hand back. It is an outage, and it
                # is delivered like one.
                self._append_failed(stream_id, events, store_span, e)
            except Exception as e:  # noqa: BLE001 -- see `_append_failed`; the store is not allowed to take delivery down with it
                self._end_append(batch, None)
                self._append_failed(stream_id, events, store_span, e)
            else:
                self._end_append(batch, positions)
                appended = True
                store_span.set_attribute("event_store.new_version", new_version)
                store_span.set_attribute(EventDelivery.APPEND_OUTCOME, EventDelivery.APPENDED)

                logger.debug(
                    "events_persisted",
                    stream_id=stream_id,
                    events_count=len(events),
                    new_version=new_version,
                )

        if not appended:
            # Delivered unpersisted, outside the append span: see `_append_failed`.
            for event in events:
                self._deliver(event)
            return expected_version

        # Then publish to handlers, on this thread, before returning -- the
        # delivery semantics are unchanged, and deliberately so: metrics, audit,
        # security and enforcement handlers are all called inline today, and
        # every caller and test that reads a result after publishing depends on
        # that.
        for event in events:
            self._deliver(event)

        # Only now record how far delivery got. The order is the whole point:
        # append, deliver, then mark. A crash before the mark re-delivers on the
        # next sweep instead of losing the events, which is why handlers must be
        # idempotent on `event_id`.
        if batch is not None:
            self._advance_dispatch_checkpoint(batch, positions, len(events))

        return new_version

    def _tracks_dispatch(self) -> bool:
        return self._dispatch_checkpoint is not None and self._event_store.can_replay

    def _append(
        self, stream_id: str, events: list[DomainEvent], expected_version: int | None, with_positions: bool
    ) -> AppendResult:
        """Append through the store; ask it where the batch went only when a dispatch mark needs to know.

        `expected_version` None appends at the end.
        """
        if with_positions and _reports_positions(self._event_store):
            return self._event_store.append_with_positions(stream_id, events, expected_version)
        if expected_version is None:
            return AppendResult(self._event_store.append_at_end(stream_id, events))
        return AppendResult(self._event_store.append(stream_id, events, expected_version))

    def _hold_for_leftovers(self) -> None:
        """Before this bus's first append, hold the mark where it is if the log already runs past it.

        Rows above the stored mark at that point were appended by a previous
        run and never delivered; they are the startup sweep's to deliver. They
        belong to no batch here, so without the hold the first publish would
        carry the mark over them and a sweep that ran after it would skip them.
        `dispatch_pending` lifts the hold. If the log cannot be read, the hold
        is at 0: the mark stays put rather than guess.
        """
        if self._leftovers_checked or self._dispatch_checkpoint is None:
            return
        with self._leftovers_lock:
            if self._leftovers_checked:
                return
            try:
                stored = self._dispatch_checkpoint.read()
                ahead = next(iter(self._event_store.read_all(from_position=stored, limit=1)), None) is not None
                hold = stored if ahead else None
            except Exception as e:  # noqa: BLE001 -- fault-barrier: publishing must not fail on a check for leftovers
                logger.warning("dispatch_leftover_check_failed", error=str(e))
                hold = 0
            with self._in_flight_lock:
                self._sweep_hold = hold
            self._leftovers_checked = True

    def _begin_batch(self) -> int:
        """Register a batch about to be appended. Its positions will be above every position known now."""
        with self._in_flight_lock:
            self._next_batch += 1
            self._appending[self._next_batch] = self._highest_known
            return self._next_batch

    def _end_append(self, batch: int | None, positions: tuple[int, ...] | None) -> None:
        """The append returned. A batch with positions is now being delivered; one without holds nothing back."""
        if batch is None:
            return
        with self._in_flight_lock:
            self._appending.pop(batch, None)
            if positions:
                self._delivering[batch] = min(positions)
                self._highest_known = max(self._highest_known, max(positions))

    def _delivered(self, batch: int, positions: tuple[int, ...]) -> int:
        """Record a batch as delivered and return how far the mark may now go.

        Up to the highest position this process has delivered, but never as
        far as a batch still in flight: not past one being delivered, and not
        past the highest position known when one still being appended started.
        """
        with self._in_flight_lock:
            self._delivering.pop(batch, None)
            self._delivered_to = max(self._delivered_to, max(positions))
            mark = self._delivered_to
            for floor in self._appending.values():
                mark = min(mark, floor)
            for lowest in self._delivering.values():
                mark = min(mark, lowest - 1)
            if self._sweep_hold is not None:
                mark = min(mark, self._sweep_hold)
            return mark

    def _advance_dispatch_checkpoint(self, batch: int, positions: tuple[int, ...] | None, appended: int) -> None:
        """Move the delivery high-water mark past the events just handed over.

        The positions come from the append itself (#2357). The mark goes to the
        highest position this process has delivered, held below any batch it
        still has in flight. Two consequences, stated rather than discovered.
        Under sustained publishing the mark trails the head until publishing
        pauses, so a crash re-delivers a little more than it strictly must,
        which at-least-once allows. And a publisher that dies mid-delivery
        keeps its batch in flight, so the mark stays below it for the rest of
        the run and the next start's sweep delivers it, along with everything
        after it, instead of skipping it. The bookkeeping is this process's
        only, as the sweep is (see `IDispatchCheckpoint`).

        A store that cannot say where it wrote (`positions` is None) gets what
        every store used to get: the positions are found by re-reading the
        tail after the mark. That is right for one publisher at a time; two
        that read the same mark take the same rows and leave it behind.
        """
        if self._dispatch_checkpoint is None:
            return
        try:
            if positions:
                mark = self._delivered(batch, positions)
                if mark > 0:
                    self._dispatch_checkpoint.advance(mark)
                return
            start = self._dispatch_checkpoint.read()
            found = [pos for pos, _, _ in self._event_store.read_all(from_position=start, limit=appended)]
            if found:
                self._dispatch_checkpoint.advance(max(found))
        except Exception as e:  # noqa: BLE001 -- fault-barrier: a checkpoint failure must not undo a delivered publish
            # Leaving the mark behind costs a re-delivery on the next sweep.
            # Raising here would fail a publish whose handlers have already run.
            logger.warning("dispatch_checkpoint_advance_failed", error=str(e))

    def dispatch_pending(self) -> int:
        """Deliver everything appended but not yet handed to handlers.

        Called once at startup. The window it closes is real and was open
        forever: `publish_to_stream` commits the append and then calls handlers,
        so a process that died in between left events durably stored and never
        delivered, with nothing that would ever look again.

        Events are re-read from the store, so handlers receive deserialized
        copies rather than the instances an aggregate emitted. That is inherent
        to recovery -- the originals died with the process -- and is the second
        reason handlers must key on `event_id` rather than on identity.

        Returns:
            How many events were delivered.
        """
        if self._dispatch_checkpoint is None or not self._event_store.can_replay:
            return 0

        start = self._dispatch_checkpoint.read()
        delivered = 0
        for position, _stream_id, event in self._event_store.read_all(from_position=start, limit=_SWEEP_LIMIT):
            # `_deliver`, emphatically not `publish`: these events came *out* of
            # the store. Publishing them would append them again, so every
            # restart would rewrite its own tail into the log and the history
            # would grow a duplicate copy of itself each time.
            self._deliver(event, mode=EventDelivery.RECOVERED)
            self._dispatch_checkpoint.advance(position)
            delivered += 1

        if delivered < _SWEEP_LIMIT:
            # The sweep reached the head, so nothing left behind by an earlier
            # run is below the mark any more, and nothing need be checked for.
            with self._in_flight_lock:
                self._sweep_hold = None
            self._leftovers_checked = True

        if delivered:
            logger.warning(
                "undelivered_events_recovered",
                count=delivered,
                from_position=start,
                detail="events were persisted but never handed to handlers; a previous run ended between the two",
            )
        return delivered

    def publish_aggregate_events(
        self,
        aggregate_type: str,
        aggregate_id: str,
        events: list[DomainEvent],
        expected_version: int = APPEND_AT_END,
    ) -> int:
        """
        Convenience method for publishing aggregate events.

        Constructs stream_id from aggregate type and ID.

        Args:
            aggregate_type: Type of aggregate (e.g., "mcp_server", "mcp_server_group")
            aggregate_id: Unique identifier of the aggregate
            events: Events collected from aggregate
            expected_version: Expected version for concurrency

        Returns:
            New stream version.
        """
        stream_id = stream_id_for(aggregate_type, aggregate_id)
        return self.publish_to_stream(stream_id, events, expected_version)

    def publish_hook(self, event: DomainEvent, phase: HookPhase) -> None:
        """Deliver a phase-tagged hook to hook subscribers (MCP PR #2624).

        Unlike :meth:`publish`, this does NOT run flat event handlers or
        persist the event; it delivers a single ``Hook`` carrying the given
        wire-level phase (``HookPhase.REQUEST`` / ``HookPhase.RESPONSE``).
        This is the phase-aware delivery path used by ``interceptor/invoke``,
        letting subscribers observe both the request and response legs.

        Args:
            event: The domain event to wrap.
            phase: Wire-level phase for this delivery.
        """
        tracer = get_tracer(__name__)
        with tracer.start_as_current_span(f"event.publish_hook.{phase.value}") as span:
            span.set_attribute("event.type", event.__class__.__name__)
            span.set_attribute("hook.phase", phase.value)
            self._publish_hook(event, phase, span)

    def _publish_hook(self, event: DomainEvent, phase: HookPhase, span: object) -> None:
        with self._lock:
            subscribers = list(self._hook_subscribers)
            seq = self._hook_sequence
            self._hook_sequence += 1

        if not subscribers:
            return

        hook = Hook(event=event, phase=phase, sequence_number=seq)
        for subscriber in subscribers:
            try:
                subscriber.on_hook(hook)
            except Exception as e:  # noqa: BLE001 -- fault-barrier: hook subscriber errors must not break event publishing
                logger.exception(
                    "hook_subscriber_error",
                    event_type=event.__class__.__name__,
                    phase=phase.value,
                    subscriber=type(subscriber).__name__,
                    error=str(e),
                )
                record_handled_failure(span, e)

    def clear(self) -> None:
        """Clear all subscriptions (mainly for testing)."""
        with self._lock:
            self._handlers.clear()
            self._hook_subscribers.clear()
            self._hook_sequence = 0


# Global event bus instance
_global_event_bus: EventBus | None = None
_global_bus_lock = threading.Lock()


def get_event_bus() -> EventBus:
    """
    Get the global event bus instance (singleton pattern).

    Returns:
        The global EventBus instance
    """
    global _global_event_bus

    if _global_event_bus is None:
        with _global_bus_lock:
            if _global_event_bus is None:
                _global_event_bus = EventBus()

    return _global_event_bus


def reset_event_bus() -> None:
    """Reset the global event bus (mainly for testing)."""
    global _global_event_bus

    with _global_bus_lock:
        _global_event_bus = None
