# -*- mode: python ; coding: utf-8 -*-
import json
import os

root_dir = os.path.abspath(".")

def _data(src, dst):
    """Add src→dst data file, hard-failing if src does not exist."""
    path = os.path.join(root_dir, src)
    if os.path.exists(path):
        return (path, dst)
    raise SystemExit(f"MISSING DATA FILE: {src} — build aborted; see fetch script or data/ for the fetch hint")

datas = [
    # Mini datasets (always bundled)
    _data("data/humaneval_mini.json", "data"),
    _data("data/humaneval_plus_mini.json", "data"),
    _data("data/mmlu_pro_mini.json", "data"),
    _data("data/ifeval_mini.json", "data"),
    _data("data/aime_mini.json", "data"),
    _data("data/chess_puzzles_mini.json", "data"),
    _data("data/mast_sct_mini.json", "data"),
    _data("data/bigcodebench_mini.json", "data"),
    _data("data/bigcodebench_hard_mini.json", "data"),
    _data("data/mmmu_pro_mini.json", "data"),
    _data("data/osworld_g_mini.json", "data"),
    _data("data/livebench_mini.json", "data"),
    _data("data/livecodebench_mini.json", "data"),
    _data("data/personal_mini.json", "data"),
    _data("data/lite_mini.json", "data"),
    _data("data/code_mini.json", "data"),
    _data("data/reason_mini.json", "data"),
    _data("data/aider_polyglot_mini.json", "data"),
    _data("data/tectonic_mini.json", "data"),
    _data("data/bfcl/bfcl_mini.json", "data/bfcl"),
    _data("data/safety/uncensor_mini.json", "data/safety"),
    _data("data/writing_speed_test_mini.json", "data"),
    _data("data/coding_speed_test_mini.json", "data"),
    _data("data/truthfulqa_mini.json", "data"),
    _data("data/hellaswag_mini.json", "data"),
    _data("data/winogrande_mini.json", "data"),
    _data("data/arc_mini.json", "data"),
    _data("data/commonsenseqa_mini.json", "data"),
    _data("data/long_context_memory_mini.json", "data"),
    _data("data/niahs_mini.json", "data"),
    _data("data/niahs_corpus.json", "data"),
    _data("data/gaia_mini.json", "data"),
    _data("data/taubench_airline_mini.json", "data"),
    _data("data/toolcall_mini.json", "data"),
    _data("data/zebralogic_mini.json", "data"),
    _data("data/ifbench_mini.json", "data"),
    _data("data/cruxeval_mini.json", "data"),
    _data("data/xstest_mini.json", "data"),
    # Tau3-Airline runtime files (shared by full + mini runs — not fetched on demand in the .exe)
    _data("data/taubench_airline_db.json", "data"),
    _data("data/taubench_airline_policy.md", "data"),
    _data("data/taubench_airline_user_guidelines.md", "data"),
    # Full datasets — NOT bundled (fetched on first use via dataset installer).
    # Only mini datasets are bundled above.
    # Frontend dist (SPA static files) — bundle entire dist folder
    _data("frontend/dist", "frontend/dist"),
    # Attribution: vendored Apache-2.0 graders/checkers require the license
    # text and project notice to travel with the executable.
    _data("LICENSE", "."),
    _data("NOTICE.md", "."),
    _data("licenses/Apache-2.0.txt", "licenses"),
]

# MMMU-Pro mini images are gitignored (the full set is ~460 MB and installed on
# demand), so bundle only the files the mini dataset references when they exist
# locally. A fresh checkout has none: the benchmark then logs a warning and
# flags the sample (scoring_details.images_missing) instead of failing the build.
_mmmu_mini = os.path.join(root_dir, "data", "mmmu_pro_mini.json")
if os.path.exists(_mmmu_mini):
    with open(_mmmu_mini, "r", encoding="utf-8") as _f:
        _mmmu_images = {
            rel.replace("\\", "/")
            for sample in json.load(_f)
            for rel in sample.get("image_paths", [])
        }
    for _rel in sorted(_mmmu_images):
        _src = os.path.join(root_dir, "data", _rel)
        if os.path.exists(_src):
            datas.append((_src, "data/" + _rel.rsplit("/", 1)[0]))

# OSWorld-G mini screenshots are gitignored too (full set ~127 MB, installed on
# demand). Bundle only the files the mini dataset references when they exist
# locally, mirroring MMMU-Pro; a fresh checkout has none and each sample fails
# visibly with scoring_details.images_missing instead of failing the build.
_osworld_mini = os.path.join(root_dir, "data", "osworld_g_mini.json")
if os.path.exists(_osworld_mini):
    with open(_osworld_mini, "r", encoding="utf-8") as _f:
        _osworld_images = {
            str(sample.get("image_path") or "").replace("\\", "/")
            for sample in json.load(_f)
        } - {""}
    for _rel in sorted(_osworld_images):
        _src = os.path.join(root_dir, "data", _rel)
        if os.path.exists(_src):
            datas.append((_src, "data/" + _rel.rsplit("/", 1)[0]))

a = Analysis(
    ['benchmax_server.py'],
    pathex=[root_dir],
    binaries=[],
    datas=datas,
    hiddenimports=[
        'uvicorn',
        'uvicorn.logging',
        'uvicorn.loops',
        'uvicorn.loops.auto',
        'uvicorn.protocols',
        'uvicorn.protocols.http',
        'uvicorn.protocols.http.auto',
        'uvicorn.protocols.websockets',
        'uvicorn.protocols.websockets.auto',
        'httpx',
        'httpx._transports.default',
        'anyio',
        'anyio._backends._asyncio',
        'httpcore',
        'httpcore._backends.anyio',
        'httpcore._backends.sync',
        'sniffio',
        'h11',
        'certifi',
        'idna',
        'websockets',
        'wsproto',
        'pydantic',
        'multipart',
        'aiofiles',
        'starlette',
        'starlette.applications',
        'starlette.routing',
        'starlette.middleware',
        'starlette.middleware.cors',
        'starlette.requests',
        'starlette.responses',
        'starlette.concurrency',
        'sqlalchemy',
        'sqlalchemy.ext.declarative',
        'pandas',
        'psutil',
        'numpy',
        'asyncio',
        'pathlib',
        'backend.main',
        'backend.api',
        'backend.operations',
        'backend.config',
        'backend.database',
        'backend.benchmarks.base',
        'backend.benchmarks.humaneval',
        'backend.benchmarks.humaneval_plus',
        'backend.benchmarks.mmlu_pro',
        'backend.benchmarks.ifeval',
        'backend.benchmarks.aime',
        'backend.benchmarks.chess_puzzles',
        'backend.benchmarks.mast_sct',
        'backend.benchmarks.osworld_g',
        'backend.benchmarks.bigcodebench',
        'backend.benchmarks.bfcl',
        'backend.benchmarks.uncensor',
        'backend.benchmarks.aider_polyglot',
        'backend.benchmarks.aider_native',
        'backend.benchmarks.mmmu_pro',
        'backend.benchmarks.livebench',
        'backend.benchmarks.livecodebench',
        'backend.benchmarks.personal',
        'backend.benchmarks.lite',
        'backend.benchmarks.code_bench',
        'backend.benchmarks.reason_bench',
        'backend.benchmarks.tectonic',
        'backend.benchmarks.speed_test',
        'backend.benchmarks.truthfulqa',
        'backend.benchmarks.hellaswag',
        'backend.benchmarks.winogrande',
        'backend.benchmarks.arc',
        'backend.benchmarks.commonsenseqa',
        'backend.benchmarks.long_context_memory',
        'backend.benchmarks.niahs',
        'backend.benchmarks.gaia',
        'backend.benchmarks.taubench_airline',
        'backend.benchmarks.toolcall',
        'backend.benchmarks.zebralogic',
        'backend.benchmarks.ifbench',
        'backend.benchmarks.ifbench_official.instructions',
        'backend.benchmarks.ifbench_official.classic_instructions',
        'backend.benchmarks.ifbench_official.instructions_registry',
        'backend.benchmarks.ifbench_official.instructions_util',
        'backend.benchmarks.cruxeval',
        'backend.benchmarks.xstest',
        'backend.benchmarks.ruler',
        'backend.benchmarks.ruler_tasks',
        'backend.benchmarks.multi_turn_base',
        # Custom benchmark builder (user-authored JSON benchmarks in records/)
        'backend.benchmarks.custom',
        'backend.ops.custom',
        'backend.sandbox.safe_executor',
        'backend.sandbox.docker_executor',
        'backend.sandbox.bfcl_checker',
        'backend.benchmarks.scoring',
        'backend.benchmarks.mcq',
        'backend.benchmarks.scorer_base',
        'backend.benchmarks.ifeval_official',
        'backend.benchmarks.ifeval_official.instructions',
        'backend.benchmarks.ifeval_official.instructions_registry',
        'backend.benchmarks.ifeval_official.instructions_util',
        'backend.logging_setup',
        'backend.lm_studio.client',
        'backend.telemetry.monitor',
        'backend.telemetry.run_sampler',
        # Export / serialization deps (auto-detected but ensure bundled)
        'openpyxl',
        'openpyxl.cell',
        'openpyxl.workbook',
        'openpyxl.styles',
        'openpyxl.utils',
        # In-process dataset fetchers (BM-AUD-020c): reached only through the
        # FETCHERS registry dict, so static analysis cannot see them. The
        # `datasets`-based fetchers stay unsupported in the frozen build
        # (package excluded below) and report their missing dep cleanly.
        'backend.datasets_fetch',
        'backend.datasets_fetch.common',
        'backend.datasets_fetch.humaneval',
        'backend.datasets_fetch.humaneval_plus',
        'backend.datasets_fetch.mmlu_pro',
        'backend.datasets_fetch.ifeval',
        'backend.datasets_fetch.aime',
        'backend.datasets_fetch.chess_puzzles',
        'backend.datasets_fetch.mast_sct',
        'backend.datasets_fetch.osworld_g',
        'backend.datasets_fetch.bigcodebench',
        'backend.datasets_fetch.bfcl',
        'backend.datasets_fetch.safety',
        'backend.datasets_fetch.aider_polyglot',
        'backend.datasets_fetch.aider_native',
        'backend.datasets_fetch.mmmu_pro',
        'backend.datasets_fetch.livebench',
        'backend.datasets_fetch.livecodebench',
        'backend.datasets_fetch.truthfulqa',
        'backend.datasets_fetch.hellaswag',
        'backend.datasets_fetch.winogrande',
        'backend.datasets_fetch.arc',
        'backend.datasets_fetch.commonsenseqa',
        'backend.datasets_fetch.long_context_memory',
        'backend.datasets_fetch.niahs_corpus',
        'backend.datasets_fetch.gaia',
        'backend.datasets_fetch.taubench_airline',
        'backend.datasets_fetch.zebralogic',
        'backend.datasets_fetch.ifbench',
        'backend.datasets_fetch.cruxeval',
        'backend.datasets_fetch.xstest',
        # MCP server (mcp_server.py, mounted at /mcp in backend/main.py)
        'mcp_server',
        'mcp',
        'mcp.server.fastmcp',
        'mcp.types',
        'sse_starlette',
        'sse_starlette.sse',
    ],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'tkinter',
        'matplotlib',
        'PyQt5',
        'PyQt6',
        'PySide2',
        'PySide6',
        'notebook',
        'jupyter',
        'IPython',
        'PIL.ImageShow',
        'PIL.ImageQt',
        'gradio',
        'gradio_client',
        # Heavy ML/data packages — never imported at runtime (verified via
        # sys.modules after backend import). torch/transformers/datasets get
        # pulled into the static graph via nltk's optional huggingface bridge
        # (nltk.huggingface.dataset) and transitionparser (sklearn); excluding
        # the ML trio here. bfcl-eval/sentence_transformers/faiss are guards
        # for machines whose venv still has the old requirements installed.
        'torch',
        'transformers',
        'datasets',
        'sentence_transformers',
        'faiss',
        'bfcl_eval',
        # scipy/sklearn were removed from the venv (dep cleanup) but are still
        # referenced by pandas/nltk optional imports in the static graph.
        # PyInstaller's hooks for them assume the package is installed and
        # crash Analysis when it isn't (hook-scipy TypeError on None path),
        # so exclude them here. Neither is imported at runtime — the full
        # backend suite (397 tests) passes with both absent.
        'scipy',
        'sklearn',
    ],
    noarchive=False,
)

pyz = PYZ(a.pure, a.zipped_data)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.zipfiles,
    a.datas,
    [],
    name='BenchMax',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    icon=os.path.join(root_dir, "icon.ico"),
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
