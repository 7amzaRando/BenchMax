"""Download LOCOMO dataset and flatten into (context, question, answer) triples for long-context memory QA."""
from __future__ import annotations

import json

from backend.datasets_fetch import common

LOCOMO_URL = "https://raw.githubusercontent.com/snap-research/locomo/main/data/locomo10.json"


def fetch(target_dir, hf_token=None, progress=None, cancel=None) -> None:
    if progress is None:
        progress = lambda _msg: None  # noqa: E731
    progress("Downloading LOCOMO dataset...")
    raw = common.download_text(LOCOMO_URL, cancel=cancel)
    conversations = json.loads(raw)
    progress(f"Loaded {len(conversations)} conversations")

    category_map = {
        1: "multi_hop",
        2: "temporal",
        3: "open_domain",
        4: "single_hop",
    }

    samples = []
    for conv_idx, conv in enumerate(conversations):
        common.check_cancel(cancel)
        # LOCOMO nests the dialogue under conv["conversation"]; the old code
        # scanned conv's top level, found no session_* keys and shipped 1,542
        # samples with empty contexts.
        inner = conv.get("conversation") if isinstance(conv.get("conversation"), dict) else conv
        sessions = []
        for key in sorted(inner.keys(), key=lambda k: (len(k), k)):
            if key.startswith("session_") and not key.endswith("_date_time"):
                session_data = inner[key]
                session_time = inner.get(f"{key}_date_time")
                if session_time:
                    sessions.append(f"[{key} — {session_time}]")
                if isinstance(session_data, list):
                    for turn in session_data:
                        if isinstance(turn, dict):
                            role = turn.get("speaker", turn.get("role", "unknown"))
                            text = turn.get("text", turn.get("content", ""))
                            if text:
                                sessions.append(f"{role}: {text}")

        context = "\n".join(sessions)

        qa_data = conv.get("qa", [])
        for qa_idx, qa in enumerate(qa_data):
            answer = qa.get("answer", "")
            question = qa.get("question", "")
            category_id = qa.get("category", 0)
            category = category_map.get(category_id, "unknown")

            if not question or not answer:
                continue

            if isinstance(answer, list):
                answer = answer[0] if answer else ""

            samples.append({
                "task_id": f"long_context_memory/{conv_idx}/{qa_idx}",
                "context": context,
                "question": question,
                "answer": str(answer).strip(),
                "category": category,
            })

        if (conv_idx + 1) % 5 == 0:
            progress(f"  Processed {conv_idx + 1}/{len(conversations)} conversations, {len(samples)} QA pairs so far...")

    full_path = common.out(target_dir, "data/long_context_memory_full.json")
    common.write_json(full_path, samples, indent=2, ensure_ascii=False)
    progress(f"Saved {len(samples)} samples to {full_path}")

    mini_path = common.out(target_dir, "data/long_context_memory_mini.json")
    common.write_json(mini_path, samples[:5], indent=2, ensure_ascii=False)
    progress(f"Saved 5 samples to {mini_path}")
