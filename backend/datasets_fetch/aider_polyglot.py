"""Download the full Aider Polyglot dataset (225 exercises) from GitHub."""

from __future__ import annotations

import json
import os
import threading
import time
import urllib.error
from pathlib import Path
from typing import Callable

from backend.datasets_fetch import common

RAW_BASE = "https://raw.githubusercontent.com/Aider-AI/polyglot-benchmark/main"

# Pinned per-exercise JS toolchain configs from the upstream repo reference
# presets (e.g. @exercism/babel-preset-javascript) that are NOT installed in
# the benchmax-sandbox image and are never npm-installed — keeping them in
# extra_files makes every affected JS sample fail before a single test runs.
# The harness writes its own generic babel config when none is pinned.
_SKIP_EXTRA_FILES = {"package.json", "babel.config.js", ".babelrc", "jest.config.js"}


def fetch(target_dir: Path, hf_token: str, progress: Callable[[str], None],
          cancel: threading.Event) -> None:
    # GitHub token from the environment only: Token-Stuff.md is a dev-machine
    # secret file, not something the app reads.
    github_token = os.environ.get("GITHUB_TOKEN") or None

    def _make_request(url, accept_json=False, retries=3):
        for attempt in range(retries):
            try:
                headers = {}
                if github_token:
                    headers["Authorization"] = f"Bearer {github_token}"
                data = common.download_text(url, cancel=cancel, timeout=60,
                                              headers=headers)
                return json.loads(data) if accept_json else data
            except common.FetchCancelled:
                raise
            except urllib.error.HTTPError as e:
                if e.code == 403:
                    progress("  Rate limited, waiting 10s...")
                    time.sleep(10)
                elif attempt == retries - 1:
                    progress(f"  WARN: Failed to fetch {url}: {e}")
                    return None
                else:
                    time.sleep(2 ** attempt)
            except Exception as e:
                if attempt == retries - 1:
                    progress(f"  WARN: Failed to fetch {url}: {e}")
                    return None
                time.sleep(2 ** attempt)
        return None

    def get_all_exercises():
        """Get the exercise directory listing from GitHub API (authenticated)."""
        api_url = "https://api.github.com/repos/Aider-AI/polyglot-benchmark/git/trees/main?recursive=1"
        auth_hint = " (authenticated)" if github_token else ""
        progress(f"Fetching repo tree from GitHub API{auth_hint}...")
        data = _make_request(api_url, accept_json=True)
        if not data:
            raise RuntimeError("ERROR: Could not fetch repo tree. Check network or GitHub token.")
        entries = data.get("tree", [])

        exercises = {}
        for item in entries:
            p = item["path"]
            parts = p.split("/")
            if len(parts) >= 4 and parts[2] == "practice":
                lang = parts[0]
                ex_name = parts[3]
                key = f"{lang}/{ex_name}"
                if key not in exercises:
                    exercises[key] = {"language": lang, "exercise": ex_name, "files": []}
                exercises[key]["files"].append("/".join(parts[4:]))

        progress(f"Found {len(exercises)} exercises across {len(set(e['language'] for e in exercises.values()))} languages")
        lang_counts = {}
        for e in exercises.values():
            lang_counts[e["language"]] = lang_counts.get(e["language"], 0) + 1
        for lang, count in sorted(lang_counts.items()):
            progress(f"  {lang}: {count}")
        return exercises

    def fetch_text(url, retries=3):
        for attempt in range(retries):
            try:
                return common.download_text(url, cancel=cancel, timeout=30)
            except common.FetchCancelled:
                raise
            except Exception as e:
                if attempt == retries - 1:
                    progress(f"  WARN: Failed to fetch {url}: {e}")
                    return None
                time.sleep(2 ** attempt)

    def fetch_exercise(lang, ex_name):
        """Fetch all relevant files for a single exercise."""
        base = f"{RAW_BASE}/{lang}/exercises/practice/{ex_name}"
        meta_base = f"{base}/.meta"
        docs_base = f"{base}/.docs"

        # Read config to find solution/test file names
        config_raw = fetch_text(f"{meta_base}/config.json")
        if not config_raw:
            progress(f"  SKIP: No config for {lang}/{ex_name}")
            return None
        config = json.loads(config_raw)

        # Get instruction
        instruction = fetch_text(f"{docs_base}/instructions.md") or ""
        # Get source code (solution file)
        source_files = config.get("files", {}).get("solution", [])
        if not source_files:
            progress(f"  SKIP: No solution files in config for {lang}/{ex_name}")
            return None

        source_path = source_files[0]
        source_code = fetch_text(f"{base}/{source_path}")
        if source_code is None:
            progress(f"  SKIP: Could not fetch source for {lang}/{ex_name}")
            return None

        # Get test code
        test_files = config.get("files", {}).get("test", [])
        if not test_files:
            progress(f"  SKIP: No test files in config for {lang}/{ex_name}")
            return None

        test_path = test_files[0]
        test_code = fetch_text(f"{base}/{test_path}")
        if test_code is None:
            progress(f"  SKIP: Could not fetch test for {lang}/{ex_name}")
            return None

        # Get extra files (additional source files, build configs, etc.)
        extra_files = {}
        all_solution_files = source_files[1:]  # extra solution files beyond the main one
        for sf in all_solution_files:
            if os.path.basename(sf) in _SKIP_EXTRA_FILES:
                continue
            content = fetch_text(f"{base}/{sf}")
            if content:
                extra_files[sf] = content

        # Get editor/invalidator files if present
        for key in ("editor", "invalidator"):
            for f in config.get("files", {}).get(key, []):
                if os.path.basename(f) in _SKIP_EXTRA_FILES:
                    continue
                content = fetch_text(f"{base}/{f}")
                if content:
                    extra_files[f] = content

        return {
            "task_id": f"polyglot_{lang}_{ex_name}",
            "language": lang,
            "exercise": ex_name,
            "instruction": instruction,
            "source_code": source_code,
            "source_path": source_path,
            "test_code": test_code,
            "test_path": test_path,
            "extra_files": extra_files,
            "config": config,
        }

    exercises = get_all_exercises()

    dataset = []
    skipped = 0
    for key, info in sorted(exercises.items()):
        common.check_cancel(cancel)
        progress(f"Fetching {key}...")
        sample = fetch_exercise(info["language"], info["exercise"])
        if sample:
            dataset.append(sample)
            progress(f"  OK ({len(sample['source_code'])}b src, {len(sample['test_code'])}b test)")
        else:
            skipped += 1
            progress("  SKIPPED")

    output_path = common.out(target_dir, "data/aider_polyglot_full.json")
    common.write_json(output_path, dataset, indent=2, ensure_ascii=False)
    progress(f"\nDownloaded {len(dataset)} exercises to {output_path} ({skipped} skipped)")

    mini_path = common.out(target_dir, "data/aider_polyglot_mini.json")
    common.write_json(mini_path, dataset[:5], indent=2, ensure_ascii=False)
    progress(f"Saved {min(5, len(dataset))} samples to {mini_path}")

    # Print summary
    lang_counts = {}
    for s in dataset:
        lang_counts[s["language"]] = lang_counts.get(s["language"], 0) + 1
    for lang, count in sorted(lang_counts.items()):
        progress(f"  {lang}: {count}")
