# Known traps: services/runner-service

- A call back to tools-service from a guest => bound it by the run's deadline, not a fresh time limit per call, or a run lasts about twice its limit
- A bounded stdin open or write => count it against the same deadline
- `make api` against this service => it cannot reach it (service tokens only); use a code tool in tools-service or the tests
- A `FuncType` shared across `Linker.define_func` calls => build one per run; wasmtime takes ownership and the next run aborts
- A guest writing to a preopened directory or a stderr file => it fills the runner's disk; keep `/app` read-only and the log in memory
- A test run without the pinned build => `make wasm` first; the tests use real guests
