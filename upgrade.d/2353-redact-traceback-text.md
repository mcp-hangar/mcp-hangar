### a JSON log record carries its traceback under `exception`

A JSON log record for an exception used to carry `"exc_info": true` and no traceback. It now carries the formatted, redacted traceback as a string under `exception`, and has no `exc_info` key. A log query or alert that matched `exc_info` should match `exception` instead.

The traceback is cut at `MCP_LOG_FIELD_LENGTH_LIMIT` characters (default 2048), the same limit every string in a record has. The cut keeps the start of the traceback. To keep the last frames and the exception line of a deep traceback, raise the limit.
