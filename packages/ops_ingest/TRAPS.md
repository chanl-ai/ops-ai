# Known traps: packages/ops_ingest

- A change to what the reader gives for the same bytes => raise `READER_VERSION` (`reading/models.py`), then update the `readerVersion` pins in documents-service's `tests/fixtures/reply-*.json` and run `services/kb-service/tests/test_reply_pins.py` with `KB_REPIN=1`; stored readings are reused until it changes
- A PDF heading rule that measures font sizes => test it with a footnote smaller than the body on every page and body lines that wrap short; the body size is the size most characters are set in, summed over every line
