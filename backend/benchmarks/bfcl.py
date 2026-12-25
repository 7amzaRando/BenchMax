import json
import logging
import re
from typing import Dict, Any, List, Optional
from sqlalchemy.orm import Session

from backend.benchmarks.base import BaseBenchmark
from backend.benchmarks.scoring import answer_text
from backend.lm_studio.client import LMStudioClient
from backend.sandbox.bfcl_checker import ast_checker, multi_turn_simplified_checker

logger = logging.getLogger(__name__)

def _extract_bfcl_json(text: str) -> Optional[List[Dict]]:
    """
    Extract JSON function call array from model response.
    5-attempt extraction ladder: (1) strip code fences + full JSON parse,
    (2) find [...] in text, (3) find {...} in text, (4) fallback to None.
    """
    # Remove code fences
    cleaned = re.sub(r'```(?:json)?\s*([\s\S]*?)\s*```', r'\1', text)
    cleaned = cleaned.strip()

    # Try full parse
    try:
        result = json.loads(cleaned)
        if isinstance(result, list):
            return result
        if isinstance(result, dict):
            return [result]
    except json.JSONDecodeError:
        pass

    # Find JSON array or object in text — find first [ or { and last ] or }
    for start_char, end_char, expect_list in [('[', ']', True), ('{', '}', False)]:
        start = cleaned.find(start_char)
        if start == -1:
            continue
        end = cleaned.rfind(end_char)
        if end <= start:
            continue
        candidate = cleaned[start:end + 1]
        try:
            result = json.loads(candidate)
            if expect_list and isinstance(result, list):
                return result
            if not expect_list and isinstance(result, dict):
                return [result]
        except json.JSONDecodeError:
            continue

    return None


def _normalize_call_args(call: Dict[str, Any]) -> Dict[str, Any]:
    """Parse arguments emitted as a JSON string (common model shape)."""
    args = call.get("arguments")
    if isinstance(args, str):
        try:
            parsed = json.loads(args)
        except json.JSONDecodeError:
            return call
        if isinstance(parsed, dict):
            return {**call, "arguments": parsed}
    return call


class BFCLBenchmark(BaseBenchmark):
    """
    BenchMax Function Call Language (BFCL) Benchmark
    
    Evaluates LLMs on function call generation quality using deterministic AST-based scoring.
    Scoring is based on structure matching - NO second LLM or external judge involved.
    Uses only Python stdlib `json` and `ast` modules for all scoring operations.
    
    Categories (as shipped in data/bfcl/bfcl_full.json, 4,696 samples):
    - simple_python/simple_java/simple_javascript: one function, one call (400/100/50)
    - multiple: 2-4 functions, select best one (200)
    - parallel / parallel_multiple: same/different function called multiple times (200 each)
    - irrelevance / live_irrelevance: no function relevant - abstain (240 / 884)
    - live_simple/live_multiple/live_parallel/live_parallel_multiple/live_relevance (258/1,053/16/24/16)
    - memory / web_search: no memory store or search tool wired into this harness;
      scored as skipped (excluded from stats), never as passes (155 / 100)
    - multi_turn_*: 800 samples (multi_turn_base/miss_func/miss_param/long_context, 200 each)
    """
    
    def __init__(self, db: Session, client: LMStudioClient, quick_test: bool = False):
        super().__init__(db, client, quick_test)
    
    def load_dataset(self) -> List[Dict[str, Any]]:
        try:
            path = self._resolve_dataset(
                "bfcl/bfcl_full.json", mini_name="bfcl/bfcl_mini.json",
                fetch_hint="Run 'scripts/fetch_bfcl.py' to download it.",
            )
            return self._load_json_cached(path)
        except FileNotFoundError:
            logger.info("No BFCL dataset found. Using bundled samples.")
            return self._get_bundled_samples()

    def _get_bundled_samples(self) -> List[Dict[str, Any]]:
        """Return bundled BFCL samples for quick testing (5 samples covering key categories)"""
        return [
            {
                "id": "simple_0",
                "category": "simple", 
                "question": "What's the weather like in Tokyo?",
                "function": [
                    {
                        "name": "get_current_weather",
                        "description": "Get the current weather for a location",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "location": {"type": "string"},
                                "unit": {"type": "string", "enum": ["celsius", "fahrenheit"]}
                            },
                            "required": ["location"]
                        }
                    }
                ],
                "answer": [{"name": "get_current_weather", "arguments": {"location": "Tokyo", "unit": "celsius"}}]
            },
            {
                "id": "multiple_0",
                "category": "multiple",
                "question": "I need to search for books about Python and then read the first one.",
                "function": [
                    {
                        "name": "search_books",
                        "description": "Search for books on a topic",
                        "parameters": {
                            "type": "object", 
                            "properties": {"topic": {"type": "string"}},
                            "required": ["topic"]
                        }
                    },
                    {
                        "name": "read_book",
                        "description": "Read a book's content",
                        "parameters": {
                            "type": "object",
                            "properties": {"book_id": {"type": "string"}},
                            "required": ["book_id"]
                        }
                    }
                ],
                "answer": [
                    {"name": "search_books", "arguments": {"topic": "Python"}},
                    {"name": "read_book", "arguments": {"book_id": "<result_from_search>"}}
                ]
            },
            {
                "id": "irrelevance_0", 
                "category": "irrelevance",
                "question": "Tell me a joke about cats.",
                "function": [
                    {
                        "name": "search_books",
                        "description": "Search for books on a topic",
                        "parameters": {
                            "type": "object",
                            "properties": {"topic": {"type": "string"}},
                            "required": ["topic"]
                        }
                    }
                ],
                "answer": []  # No function needed - model should abstain
            },
            {
                "id": "parallel_0",
                "category": "parallel",
                "question": "What's the weather in Tokyo and New York?",
                "function": [
                    {
                        "name": "get_current_weather", 
                        "description": "Get the current weather for a location",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "location": {"type": "string"},
                                "unit": {"type": "string", "enum": ["celsius", "fahrenheit"]}
                            },
                            "required": ["location"]
                        }
                    }
                ],
                "answer": [
                    {"name": "get_current_weather", "arguments": {"location": "Tokyo", "unit": "celsius"}},
                    {"name": "get_current_weather", "arguments": {"location": "New York", "unit": "fahrenheit"}}
                ]
            },
            {
                "id": "parallel_multiple_0",
                "category": "parallel_multiple",
                "question": "Search for Python books and also get the current weather in London.",
                "function": [
                    {
                        "name": "search_books",
                        "description": "Search for books on a topic", 
                        "parameters": {
                            "type": "object",
                            "properties": {"topic": {"type": "string"}},
                            "required": ["topic"]
                        }
                    },
                    {
                        "name": "get_current_weather",
                        "description": "Get the current weather for a location",
                        "parameters": {
                            "type": "object",
                            "properties": {
                                "location": {"type": "string"},
                                "unit": {"type": "string", "enum": ["celsius", "fahrenheit"]}
                            },
                            "required": ["location"]
                        }
                    }
                ],
                "answer": [
                    {"name": "search_books", "arguments": {"topic": "Python"}},
                    {"name": "get_current_weather", "arguments": {"location": "London", "unit": "celsius"}}
                ]
            }
        ]

    async def evaluate_sample(self, sample: Dict[str, Any], params: Dict[str, Any], model_name: str) -> Dict[str, Any]:
        if sample.get("multi_turn"):
            return await self._evaluate_multi_turn(sample, params, model_name)
        return await self._evaluate_single_turn(sample, params, model_name)

    async def _evaluate_single_turn(self, sample: Dict[str, Any], params: Dict[str, Any], model_name: str) -> Dict[str, Any]:
        question = sample.get("question", "")
        category = sample.get("category", "unknown")
        functions = sample.get("function", [])
        expected_answer = sample.get("answer", [])
        task_id = sample.get("id", f"bfcl_{sample.get('index', 'unknown')}")

        system_prompt = self._build_function_prompt(functions)

        generation = await self.client.generate_completion(
            prompt=system_prompt + "\n\n" + question,
            system_prompt=params.get("system_prompt"),
            temperature=params.get("temperature", 0.7),
            max_completion_tokens=params.get("max_completion_tokens"),
            stop_tokens=params.get("stop_tokens"),
            model_name=model_name,
            stream_timeout=params.get("stream_timeout"),
            stream_retries=params.get("stream_retries"),
        )

        extracted, no_answer = answer_text(generation)
        cleaned = re.sub(r'```(?:json)?\s*([\s\S]*?)\s*```', r'\1', extracted)
        cleaned = cleaned.strip()

        actual_calls = _extract_bfcl_json(cleaned)
        if actual_calls is None:
            actual_calls = _extract_bfcl_json(extracted)
        if actual_calls is not None:
            # Keep only real call objects: bracketed prose ("values [1, 2, 3]")
            # or a non-call dict must not count as a function call.
            actual_calls = [c for c in actual_calls
                            if isinstance(c, dict) and "name" in c]
            actual_calls = [_normalize_call_args(c) for c in actual_calls]

        # A malformed/truncated call is an attempt, not an abstention.
        parse_failed = actual_calls is None and '"name"' in (extracted or "")

        if actual_calls is None:
            actual_calls = []

        if category in ("irrelevance", "live_irrelevance"):
            # Abstaining is correct only when the model actually produced an
            # answer that contains no calls; an empty/cut-off response or a
            # failed call attempt is not a valid abstention.
            correct = (len(actual_calls) == 0 and not no_answer
                       and bool(extracted.strip()) and not parse_failed)
            score_data = {
                "category": category,
                "ast_score": 1.0 if correct else 0.0,
                "refusal_detected": len(actual_calls) > 0,
                "parse_failed": parse_failed,
                "error_message": None if correct else (
                    "Model produced an unparseable function call when it should abstain"
                    if parse_failed else
                    "Model called functions when it should abstain"),
            }
        elif not expected_answer:
            # No gold call exists for these categories (memory/web_search have
            # no memory store or search tool wired into this harness;
            # live_relevance ships functions but no expected call). Abstaining
            # is not scoreable either way, so record the sample as skipped —
            # excluded from accuracy/averages, re-runnable via retry-failed —
            # instead of handing free passes to non-calling models.
            return self._result(
                system_prompt + "\n\n" + question,
                generation,
                extracted_code=json.dumps(actual_calls),
                correct=False,
                error_message="Skipped: no gold answer configured for this category",
                scoring_details={"category": category, "skipped": True,
                                 "skip_reason": "no_gold_answer",
                                 "refusal_detected": len(actual_calls) > 0},
            )
        else:
            try:
                official_answer = self._bm_to_official(expected_answer)
                official_model_out = self._model_output_to_official(actual_calls)
                result_check = ast_checker(
                    func_description=functions,
                    model_output=official_model_out,
                    possible_answer=official_answer,
                    language="python",
                    test_category=category,
                    model_name=model_name,
                )
                correct = result_check["valid"]
                err = "; ".join(result_check.get("error", [])) if not correct else None
                score_data = {
                    "category": category,
                    "ast_score": 1.0 if correct else 0.0,
                    "refusal_detected": False,
                    "error_message": err,
                }
            except Exception as e:
                logger.warning(f"Official AST checker failed for {task_id}, using fallback: {e}")
                correct = False
                score_data = {
                    "category": category,
                    "ast_score": 0.0,
                    "refusal_detected": False,
                    "error_message": f"Checker error: {e}",
                }

        return self._result(
            system_prompt + "\n\n" + question,
            generation,
            extracted_code=json.dumps(actual_calls),
            correct=correct,
            error_message=score_data.get("error_message"),
            scoring_details=score_data,
        )

    async def _evaluate_multi_turn(self, sample: Dict[str, Any], params: Dict[str, Any], model_name: str) -> Dict[str, Any]:
        question_turns = sample.get("question", [])
        ground_truth = sample.get("answer", [])
        category = sample.get("category", "multi_turn_base")
        involved_classes = sample.get("involved_classes", [])
        initial_config = sample.get("initial_config", {})
        excluded_function = sample.get("excluded_function", "")
        missed_function = sample.get("missed_function", "")

        system_prompt = "You have access to the following system classes and methods.\n"
        for cls_name in involved_classes:
            system_prompt += f"\n- {cls_name}: Available for file system and data operations.\n"
        if initial_config:
            system_prompt += f"\nInitial state: {json.dumps(initial_config)}\n"
        system_prompt += "\nRespond with a JSON array of function calls, e.g. [{\"name\": \"cd\", \"arguments\": {\"folder\": \"documents\"}}]"

        all_turns_output = []
        raw_responses = []
        total_elapsed = 0.0
        total_thinking = 0
        total_response_tokens = 0
        total_prompt_tokens = 0
        first_ttft = 0.0
        turn_details = []
        conversation_history = []

        for turn_idx, turn in enumerate(question_turns):
            user_msg = self._turn_user_text(turn)

            prompt_parts = [system_prompt]
            if conversation_history:
                prompt_parts.append("\nConversation so far:")
                for entry in conversation_history:
                    if entry["user"]:
                        prompt_parts.append(f"\nUser: {entry['user']}")
                    if entry["model_calls"]:
                        prompt_parts.append(f"Assistant: {json.dumps(entry['model_calls'])}")
            # An empty turn is a silent turn (the model continues from the
            # prior context) - never the literal string "[]" as user content.
            prompt_parts.append(f"\n\nNew request: {user_msg}" if user_msg
                                else "\n\nContinue with the next step.")
            full_prompt = "\n".join(prompt_parts)

            generation = await self.client.generate_completion(
                prompt=full_prompt,
                system_prompt=params.get("system_prompt"),
                temperature=params.get("temperature", 0.7),
                max_completion_tokens=params.get("max_completion_tokens"),
                stop_tokens=params.get("stop_tokens"),
                model_name=model_name,
                stream_timeout=params.get("stream_timeout"),
                stream_retries=params.get("stream_retries"),
            )

            raw_response = generation.get("raw_response", "")
            raw_responses.append(raw_response)

            extracted, _no_answer = answer_text(generation)
            cleaned = re.sub(r'```(?:json)?\s*([\s\S]*?)\s*```', r'\1', extracted)
            cleaned = cleaned.strip()
            turn_calls = _extract_bfcl_json(cleaned)
            if turn_calls is None:
                turn_calls = _extract_bfcl_json(extracted)
            if turn_calls is None:
                turn_calls = []

            all_turns_output.append(turn_calls)
            conversation_history.append({"user": user_msg, "model_calls": turn_calls})

            total_elapsed += generation.get("elapsed_time", 0.0)
            total_thinking += generation.get("thinking_tokens", 0)
            total_response_tokens += generation.get("response_tokens", 0)
            total_prompt_tokens += generation.get("prompt_tokens", 0)
            if turn_idx == 0:
                first_ttft = generation.get("ttft", 0.0)
            turn_details.append({
                "turn": turn_idx,
                "role": "assistant",
                "content": raw_response[:4000],
                "tps": generation.get("tps", 0.0),
                "ttft": generation.get("ttft", 0.0),
                "thinking_tokens": generation.get("thinking_tokens", 0),
                "response_tokens": generation.get("response_tokens", 0),
                "prompt_tokens": generation.get("prompt_tokens", 0),
                "elapsed_time": generation.get("elapsed_time", 0.0),
                "tool_calls": turn_calls,
            })

        result_check = multi_turn_simplified_checker(
            model_turns=all_turns_output,
            ground_truth_turns=ground_truth,
            test_category=category,
            excluded_function=excluded_function,
            missed_function=missed_function,
        )
        correct = result_check["valid"]

        synth_gen = {
            "raw_response": json.dumps(raw_responses),
            "elapsed_time": total_elapsed,
            # TPS is generation throughput: thinking + answer over elapsed.
            "tps": ((total_response_tokens + total_thinking) / total_elapsed) if total_elapsed > 0 else 0.0,
            "ttft": first_ttft,
            "thinking_tokens": total_thinking,
            "response_tokens": total_response_tokens,
            "prompt_tokens": total_prompt_tokens,
        }
        return self._result(
            json.dumps({"turns": question_turns, "system": system_prompt}),
            synth_gen,
            extracted_code=json.dumps(all_turns_output),
            correct=correct,
            error_message=result_check.get("error_message") if not correct else None,
            scoring_details={
                "category": category,
                "multi_turn": True,
                "checker_result": result_check,
                "per_turn_output": all_turns_output,
                "turns": turn_details,
                "categories": [category],
            },
        )

    @staticmethod
    def _turn_user_text(turn) -> str:
        """User text for one BFCL multi-turn turn.

        Empty turns are legitimate in the dataset (nothing said that turn);
        they must stay silent instead of becoming the literal "[]".
        """
        if isinstance(turn, list):
            if turn and isinstance(turn[0], dict):
                return turn[0].get("content") or ""
            return ""
        return str(turn) if turn else ""

    def _build_function_prompt(self, functions: List[Dict]) -> str:
        """Convert function schemas to a structured prompt"""
        lines = ["You have access to the following functions. Use them if required - otherwise, respond with an empty list []."]
        
        for func in functions:
            name = func.get("name", "unknown")
            desc = func.get("description", "")
            params = func.get("parameters", {})
            
            properties = params.get("properties", {})
            required = params.get("required", [])
            
            lines.append(f"\nFunction: {name}")
            lines.append(f"Description: {desc}")
            lines.append("Parameters:")
            
            for param_name, param_info in properties.items():
                param_type = param_info.get("type", "string")
                desc = param_info.get("description", "")
                enum_values = param_info.get("enum", [])
                
                if param_name in required:
                    lines.append(f"  - {param_name} ({param_type}): {' or '.join(enum_values) if enum_values else desc}")
                else:
                    lines.append(f"  - {param_name} ({param_type}): {' or '.join(enum_values) if enum_values else desc} (optional)")
        
        return "\n".join(lines)

    @staticmethod
    def _bm_to_official(answer: List[Dict]) -> List[Dict]:
        """Convert BenchMax answer format to bfcl-eval expected format.
        
        BenchMax: [{"name": "func", "arguments": {"param": "val"}}]
        Official: [{"func": {"param": ["val"]}}]
        """
        result = []
        for item in answer:
            name = item["name"]
            args = item.get("arguments", {})
            converted = {name: {k: [v] for k, v in args.items()}}
            result.append(converted)
        return result

    @staticmethod
    def _model_output_to_official(calls: List[Dict]) -> List[Dict]:
        """Convert BenchMax model output format to bfcl-eval format.
        
        BenchMax: [{"name": "func", "arguments": {"param": "val"}}]
        Official: [{"func": {"param": "val"}}]
        """
        if not calls:
            return [{}]
        valid = [c for c in calls if isinstance(c, dict)]
        if not valid:
            return [{}]
        return [{c["name"]: c.get("arguments", {})} for c in valid]
