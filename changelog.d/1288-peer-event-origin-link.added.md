**core:** a replica's delivery of a peer's event now links to the trace that
produced it. Until now `event.publish.<Type>` with
`hangar.event.delivery_mode=tailed` was the root of a trace that said nothing
about the operation on the other replica. An append under an active span now
stores that span's W3C `traceparent` and the producing instance in the event
row's `metadata` column, and the tailed delivery span carries one link to it. It
stays the root of its own trace. The column existed and was unused, so there is
no migration, and replicas on the previous version can share the log during a
rollout. An event with no stored origin, or a malformed one, loads as before and
gets no link. Which handlers run, the tail cursor and replay are unchanged
