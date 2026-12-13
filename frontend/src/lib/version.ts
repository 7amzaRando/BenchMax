// Single source of truth for the version/benchmark-count strings shown in the
// UI. Bump `APP_VERSION` on every release alongside frontend/package.json,
// backend/version.py and PROJECT_STATE.md. `tests/test_project_invariants.py`
// pins APP_VERSION to package.json so they can't drift apart.
export const APP_VERSION = '3.0.2'
export const BENCHMARK_COUNT = 36
