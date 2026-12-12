import json
import logging
import os
import re
import time
from pathlib import Path
from typing import Dict, Any, List

from backend.benchmarks.base import BaseBenchmark, resolve_data_file
from backend.benchmarks.scoring import answer_text, NO_ANSWER_ERROR
from backend.sandbox.safe_executor import SandboxUnavailableError, check_correctness_aider
from backend.sandbox.docker_executor import aider_sample_needs_network

logger = logging.getLogger(__name__)


def _java_test_class(test_src_name: str) -> str:
    """Derive the JUnit test class from the TEST file path (not source).

    Passing the source path (e.g. Tree.java) yields a wrong class (TreeTest)
    when the real test class differs (e.g. PovTest.java → PovTest).
    """
    stem = Path(test_src_name).stem
    if stem.endswith("Test"):
        return stem
    return stem.replace("Test", "") + "Test"


def _cpp_test_rel(src_name: str, test_rel: str | None = None) -> str:
    """Test file location, suffix-safe. Prefers the dataset test_path."""
    if test_rel:
        return test_rel
    if src_name.endswith(".cpp"):
        return src_name[:-4] + "_test.cpp"
    return src_name + "_test.cpp"


# Languages covered by the Docker image (benchmax-sandbox has all toolchains
# at system paths).


def _write_temp_workspace(sample: Dict[str, Any], edited_code: str, tmpdir: str) -> None:
    """Write the grading workspace (source + tests + toolchain files).

    MIRROR: backend/sandbox/container_runner.py::_write_workspace implements
    the same layout for the Docker path. The container copy is stdlib-only
    (baked into the benchmax-sandbox image, no backend imports allowed), so
    the two cannot share code — keep them in sync. tests/test_aider_workspace_sync.py
    fails if their outputs diverge.
    """
    lang = sample.get("language", "")

    def write_file(rel_path: str, content: str):
        full = os.path.join(tmpdir, rel_path)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8") as f:
            f.write(content)

    write_file(sample.get("source_path", ""), edited_code)

    test_content = sample.get("test_code", "")
    if lang == "cpp":
        header_name = Path(sample.get("source_path", "")).stem + ".h"
        source_name = Path(sample.get("source_path", "")).name
        test_content = re.sub(
            r'#include\s+"' + re.escape(header_name) + r'"',
            '#include "' + source_name + '"',
            test_content,
        )
    write_file(sample.get("test_path", ""), test_content)

    extra_files = sample.get("extra_files") or {}
    for rel_path, content in extra_files.items():
        write_file(rel_path, content)

    if lang == "javascript":
        # Only write generic toolchain files when the dataset doesn't ship
        # its own (some samples pin a specific babel preset in extra_files).
        if "babel.config.js" not in (extra_files or {}):
            write_file("babel.config.js",
                       "module.exports = { presets: ['@babel/preset-env'] };\n")
        if "package.json" not in (extra_files or {}):
            write_file("package.json", json.dumps({
                "name": "aider-polyglot-js",
                "private": True,
                "jest": {
                    "transform": {"^.+\\.jsx?$": "babel-jest"},
                },
            }))

    if lang == "go":
        has_mod = any(k.endswith("go.mod") for k in (extra_files or {}))
        if not has_mod:
            write_file("go.mod", "module aider_polyglot\n\ngo 1.22\n")


class AiderPolyglotBenchmark(BaseBenchmark):
    def __init__(self, db, client, quick_test=False):
        super().__init__(db, client, quick_test)

    @staticmethod
    def _activate_all_tests(language: str, test_code: str) -> str:
        if language == "javascript":
            test_code = re.sub(r'\bxtest\b', 'test', test_code)
            test_code = re.sub(r'\bxit\b', 'it', test_code)
            test_code = re.sub(r'\bxdescribe\b', 'describe', test_code)
            return test_code
        elif language == "java":
            return re.sub(r'^\s*@Disabled\b.*$', '', test_code, flags=re.MULTILINE)
        elif language == "rust":
            return re.sub(r'^\s*#\[ignore\]\s*\n?', '', test_code, flags=re.MULTILINE)
        return test_code

    def load_dataset(self) -> List[Dict[str, Any]]:
        filename = "aider_polyglot_mini.json" if self.quick_test else "aider_polyglot_full.json"
        self.dataset_path = resolve_data_file(__file__, filename)
        if not self.dataset_path:
            logger.warning("Full Aider Polyglot dataset not found, falling back to mini dataset")
            self.dataset_path = resolve_data_file(__file__, "aider_polyglot_mini.json")
        samples = self._load_json_cached(self.dataset_path)
        for sample in samples:
            sample["test_code"] = self._activate_all_tests(sample["language"], sample["test_code"])
        return samples

    @staticmethod
    def _extract_edited_code(raw_text: str) -> str:
        if not raw_text or not raw_text.strip():
            return ""

        lang_tags = r"(python|javascript|js|java|go|rust|cpp|c\+\+|c|csharp|typescript|ts)"
        patterns = [
            re.compile(r"```" + lang_tags + r"\s*\n(.*?)```", re.DOTALL | re.IGNORECASE),
            re.compile(r"```\s*\n(.*?)```", re.DOTALL),
            re.compile(r"```(.*?)```", re.DOTALL),
        ]

        tagged = patterns[0]
        matches = [m for m in tagged.finditer(raw_text)
                   if (m.group(tagged.groups) or "").strip()]
        if matches:
            # Last fenced block wins: models that iterate (partial fix, then
            # the final complete file) must be graded on the final answer,
            # matching zebralogic's last-block rule.
            return matches[-1].group(tagged.groups).strip()

        # Untagged fences are ambiguous: models often close with a plain
        # fenced summary after the code. Prefer the LONGEST block (almost
        # always the code) rather than the last one, which could be prose.
        for pat in patterns[1:]:
            matches = [m for m in pat.finditer(raw_text)
                       if (m.group(pat.groups) or "").strip()]
            if matches:
                return max(matches, key=lambda m: len(m.group(pat.groups))).group(pat.groups).strip()

        lines = raw_text.strip().split("\n")
        code_lines = []
        for line in lines:
            s = line.strip()
            if not s:
                continue
            if any(s.startswith(kw) for kw in [
                "import", "from", "def ", "class ", "function", "func ",
                "const ", "let ", "var ", "export", "public ", "private ",
                "package", "use ", "fn ", "struct ", "enum ", "#include",
                "using ", "pub ", "impl ", "namespace ", "return", "if ",
                "for ", "while ", "with ", "TEST", "EXPECT", "ASSERT",
                "console.", "expect(", "describe(", "test(", "it(",
            ]):
                code_lines.append(line)
            elif code_lines:
                code_lines.append(line)

        if len(code_lines) > 2:
            return "\n".join(code_lines).strip()

        return raw_text.strip()

    @staticmethod
    def _build_prompt(sample: Dict[str, Any]) -> str:
        lang = sample.get("language", "")
        parts = [
            f"Edit the file `{sample.get('source_path', '')}` to make all tests pass.",
            "",
            "Instructions:",
            sample.get("instruction", ""),
            "",
            f"Current source code (`{sample.get('source_path', '')}`):",
            f"```{lang}",
            sample.get("source_code", ""),
            "```",
            "",
            "Output ONLY the edited file content (the complete file).",
        ]
        return "\n".join(parts)

    @staticmethod
    def _build_retry_prompt(sample: Dict[str, Any], edited_code: str,
                            test_output: str) -> str:
        """Second-attempt prompt.

        Shows the model the code IT produced on attempt 1 (not the original
        stub) plus the failure output, mirroring aider's in-conversation retry.
        Re-deriving the fix from the untouched source lost the model's own
        context and depressed pass_rate_2.
        """
        return (
            f"The tests failed for `{sample.get('source_path', '')}`.\n"
            f"Fix the code to pass all tests. Do not modify the tests.\n\n"
            f"Instructions:\n{sample.get('instruction', '')}\n\n"
            f"Your previous attempt (the current file content):\n"
            f"```{sample.get('language', '')}\n{edited_code}\n```\n\n"
            f"Test output:\n```\n{test_output}\n```\n\n"
            f"Output ONLY the complete edited file content."
        )

    async def evaluate_sample(self, sample: Dict[str, Any],
                              params: Dict[str, Any],
                              model_name: str) -> Dict[str, Any]:
        prompt = self._build_prompt(sample)

        # Security policy: ALL grading runs with --network none. Three Rust
        # samples ship manifests with external crates.io dependencies; we skip
        # them cleanly (before spending model tokens) instead of granting the
        # container egress to the host/LAN. Skipped samples are excluded from
        # accuracy/token averages by the stats layer.
        if aider_sample_needs_network(sample):
            logger.warning(
                "Aider %s: skipping sample — requires network_dependency "
                "(external crates) but grading is fully offline",
                sample.get("source_path", sample.get("task_id", "?")),
            )
            return {
                "prompt": prompt, "raw_response": "", "extracted_code": "",
                "correct": False,
                "error_message": "Skipped: network_dependency (external crates require network; grading is offline)",
                "elapsed_time": 0.0, "tps": 0.0, "ttft": 0.0,
                "thinking_tokens": 0, "response_tokens": 0, "prompt_tokens": 0,
                "scoring_details": {
                    "category": sample.get("language", "unknown"), "attempts": 0,
                    "skipped": True, "skip_reason": "network_dependency",
                },
            }

        gen = await self.client.generate_completion(
            prompt=prompt,
            system_prompt=params.get("system_prompt"),
            temperature=params.get("temperature", 0.0),
            max_completion_tokens=params.get("max_completion_tokens", 4096),
            stop_tokens=params.get("stop_tokens"),
            model_name=model_name,
        )

        raw_response = gen["raw_response"]

        # Grade only the think-stripped answer — never the reasoning stream.
        answer_content, no_answer = answer_text(gen)
        candidates = [self._extract_edited_code(answer_content)]

        edited_code = next((c for c in candidates if c and len(c) > 10), "")

        if not edited_code:
            return {
                "prompt": prompt, "raw_response": raw_response,
                "extracted_code": "", "correct": False,
                "error_message": (NO_ANSWER_ERROR if no_answer else "No code extracted from model response"),
                "elapsed_time": gen["elapsed_time"],
                "tps": gen["tps"], "ttft": gen["ttft"],
                "thinking_tokens": gen["thinking_tokens"],
                "response_tokens": gen["response_tokens"],
                "prompt_tokens": gen.get("prompt_tokens", 0),
                "scoring_details": {"category": sample.get("language", "unknown"), "attempts": 1},
            }

        _t0 = time.monotonic()
        try:
            tr = check_correctness_aider(
                sample, edited_code,
                timeout=300,
            )
        except SandboxUnavailableError as e:
            # Docker unreachable: never graded — skip, don't fail.
            logger.warning("Aider %s: Docker unavailable mid-run (%s) — skipping",
                           sample.get("source_path", ""), e)
            return {
                "prompt": prompt, "raw_response": raw_response,
                "extracted_code": edited_code, "correct": False,
                "error_message": f"Skipped: {e}",
                "elapsed_time": gen["elapsed_time"],
                "tps": gen["tps"], "ttft": gen["ttft"],
                "thinking_tokens": gen["thinking_tokens"],
                "response_tokens": gen["response_tokens"],
                "prompt_tokens": gen.get("prompt_tokens", 0),
                "scoring_details": {"category": sample.get("language", "unknown"), "attempts": 1,
                                     "skipped": True, "skip_reason": "docker_unavailable"},
            }
        _test_secs_1 = time.monotonic() - _t0

        if tr["success"]:
            return {
                "prompt": prompt, "raw_response": raw_response,
                "extracted_code": edited_code, "correct": True,
                "error_message": None,
                "elapsed_time": gen["elapsed_time"] + _test_secs_1,
                "tps": gen["tps"], "ttft": gen["ttft"],
                "thinking_tokens": gen["thinking_tokens"],
                "response_tokens": gen["response_tokens"],
                "prompt_tokens": gen.get("prompt_tokens", 0),
                "scoring_details": {"category": sample.get("language", "unknown"), "attempts": 1},
            }

        test_output = (tr.get("stdout", "") + "\n" + tr.get("stderr", ""))[:3000]

        retry_prompt = self._build_retry_prompt(sample, edited_code, test_output)

        gen2 = await self.client.generate_completion(
            prompt=retry_prompt,
            system_prompt=params.get("system_prompt"),
            temperature=params.get("temperature", 0.0),
            max_completion_tokens=params.get("max_completion_tokens", 4096),
            stop_tokens=params.get("stop_tokens"),
            model_name=model_name,
        )

        # If the retry attempt is the one that looped, the stored response must
        # be the retry's text — otherwise the saved row shows attempt 1 while
        # the repetition flag came from attempt 2 (diff/debug views lie).
        if getattr(self.client, "_repetition_detected", False):
            raw_response = gen2["raw_response"]

        # Same answer-only extraction as attempt 1 (never the reasoning stream).
        answer2, _ = answer_text(gen2)
        edited_code2 = self._extract_edited_code(answer2)
        if not edited_code2 or len(edited_code2) <= 10:
            edited_code2 = edited_code

        _t1 = time.monotonic()
        try:
            tr2 = check_correctness_aider(
                sample, edited_code2,
                timeout=300,
            )
        except SandboxUnavailableError as e:
            logger.warning("Aider %s (retry): Docker unavailable (%s) — skipping",
                           sample.get("source_path", ""), e)
            return {
                "prompt": prompt, "raw_response": raw_response,
                "extracted_code": edited_code2, "correct": False,
                "error_message": f"Skipped: {e}",
                "elapsed_time": gen["elapsed_time"] + gen2.get("elapsed_time", 0.0),
                "tps": gen["tps"], "ttft": gen["ttft"],
                "thinking_tokens": (gen["thinking_tokens"] + gen2.get("thinking_tokens", 0)),
                "response_tokens": (gen["response_tokens"] + gen2.get("response_tokens", 0)),
                "prompt_tokens": (gen.get("prompt_tokens", 0) + gen2.get("prompt_tokens", 0)),
                "scoring_details": {"category": sample.get("language", "unknown"), "attempts": 2,
                                     "skipped": True, "skip_reason": "docker_unavailable"},
            }
        _test_secs_2 = time.monotonic() - _t1

        total_elapsed = (
            gen["elapsed_time"] + gen2["elapsed_time"]
            + _test_secs_1 + _test_secs_2
        )
        total_resp = gen["response_tokens"] + gen2.get("response_tokens", 0)
        total_think = gen["thinking_tokens"] + gen2.get("thinking_tokens", 0)
        # Combined throughput across both LLM calls (all generated tokens);
        # TTFT is first-token latency of the initial attempt.
        combined_tps = (
            (total_resp + total_think) / (gen["elapsed_time"] + gen2["elapsed_time"])
            if (gen["elapsed_time"] + gen2["elapsed_time"]) > 0
            else gen2["tps"]
        )
        return {
            "prompt": prompt, "raw_response": raw_response,
            "extracted_code": edited_code2,
            "correct": tr2["success"],
            "error_message": (
                None if tr2["success"]
                else (tr2.get("error") or tr2.get("stderr", "")[:500]
                      or "Tests failed after 2 attempts")
            ),
            "elapsed_time": total_elapsed,
            "tps": combined_tps,
            "ttft": gen["ttft"],
            "thinking_tokens": (
                gen["thinking_tokens"] + gen2.get("thinking_tokens", 0)
            ),
            "response_tokens": total_resp,
            "prompt_tokens": gen.get("prompt_tokens", 0) + gen2.get("prompt_tokens", 0),
            "scoring_details": {"category": sample.get("language", "unknown"), "attempts": 2},
        }
