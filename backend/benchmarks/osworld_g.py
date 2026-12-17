"""OSWorld-G (GUI grounding) — point at the UI element an instruction names.

A desktop screenshot plus a natural-language instruction; the model answers
with a click point. A prediction is correct when the point falls inside the
annotated region:

- ``box_type == "bbox"``: ``box_coordinates`` is ``[x, y, w, h]`` → converted
  to ``[x1, y1, x2, y2]`` (edges count as inside).
- ``box_type == "polygon"``: a flat ``(x, y)`` vertex list; exactly 4 numbers
  are read as a ``[x1, y1, x2, y2]`` rectangle, anything longer as a polygon
  graded with a ray-casting point-in-polygon test (boundary counts as inside).

The official annotation in ``box_coordinates`` (interpreted by ``box_type``)
is graded. ``mimo_bbox`` is an alternate annotation shipped in the dataset and
is recorded in ``scoring_details`` only.

Points are read from the answer in pixel space: ``(x, y)``, ``x, y``, ``x y``,
``<point>x y</point>`` or prose around any of those (the LAST point-like match
wins). When both values are <= 1.0 they are treated as normalized coordinates
and multiplied by the image size; otherwise they are pixels, and points
outside the image are rejected (small tolerance for rounding).
"""
import base64
import logging
import re
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from backend.benchmarks.base import BaseBenchmark
from backend.benchmarks.scoring import NO_ANSWER_ERROR, answer_text
from backend.paths import dataset_load_dirs

logger = logging.getLogger(__name__)

PROMPT_TEMPLATE = (
    "You are shown a screenshot of a computer desktop.\n"
    "\n"
    "Instruction: {instruction}\n"
    "\n"
    "Locate the UI element the instruction refers to and give the point to click on it.\n"
    "Answer with one point as normalized coordinates in [0, 1] relative to the image, "
    "written as (x, y): x=0 is the left edge and x=1 the right edge, y=0 the top edge "
    "and y=1 the bottom edge.\n"
    "Reply with the point only."
)

# Pixel tolerance when rejecting points just outside the image (rounding).
_BOUNDS_TOL = 2.0
# Float tolerance for edge/boundary containment.
_EPS = 1e-6

# A signed decimal number, including forms like ".5" and "12.".
_NUM = r"[-+]?(?:\d+(?:\.\d*)?|\.\d+)"
# Two numbers separated by a comma or whitespace: the body of every point form.
_PAIR = rf"({_NUM})\s*(?:,\s*|\s+)({_NUM})"

# Ordered point forms. All matches in the text are collected and the one that
# ends LAST wins, so a tag/bracket wrapping the same numbers beats the bare
# pair inside it and a later restatement beats an earlier one.
_POINT_PATTERNS: Tuple[Tuple[str, "re.Pattern[str]"], ...] = (
    ("point_tag", re.compile(
        rf"<point>\s*[\(\[]?\s*{_PAIR}\s*[\)\]]?\s*</point>", re.IGNORECASE)),
    ("labelled", re.compile(
        rf"\bx\s*[=:]\s*({_NUM})\s*[,;]?\s*y\s*[=:]\s*({_NUM})", re.IGNORECASE)),
    ("bracketed", re.compile(rf"[\(\[{{]\s*{_PAIR}\s*[\)\]}}]")),
    ("bare", re.compile(_PAIR)),
)


def _find_image(rel_path: str) -> Optional[Path]:
    """Resolve a sample's relative image path across every dataset folder.

    Mirrors MMMU-Pro: the JSON may come from a bundled folder while the images
    live in the persistent ROOT/data folder, so each loader directory is
    searched instead of assuming one data root.
    """
    if not rel_path:
        return None
    rel = Path(rel_path)
    if rel.is_absolute():
        return rel if rel.exists() else None
    for data_dir in dataset_load_dirs():
        candidate = data_dir / rel
        if candidate.exists():
            return candidate
    return None


def _png_dimensions(png: bytes) -> Optional[Tuple[int, int]]:
    """(width, height) from a PNG's IHDR header, or None if it isn't one."""
    if (len(png) >= 24 and png[:8] == b"\x89PNG\r\n\x1a\n"
            and png[12:16] == b"IHDR"):
        width = int.from_bytes(png[16:20], "big")
        height = int.from_bytes(png[20:24], "big")
        if width > 0 and height > 0:
            return width, height
    return None


def _sample_image_size(sample: Dict[str, Any], png: Optional[bytes]) -> Optional[Tuple[int, int]]:
    """Image size from the sample metadata, falling back to the PNG header."""
    for key in ("image_size", "image_dimensions"):
        value = sample.get(key)
        if isinstance(value, (list, tuple)) and len(value) == 2:
            try:
                width, height = int(value[0]), int(value[1])
            except (TypeError, ValueError):
                continue
            if width > 0 and height > 0:
                return width, height
    try:
        width, height = int(sample.get("image_width") or 0), int(sample.get("image_height") or 0)
    except (TypeError, ValueError):
        width = height = 0
    if width > 0 and height > 0:
        return width, height
    return _png_dimensions(png) if png else None


def _last_point_match(text: str) -> Optional[Tuple[float, float, str]]:
    """The last point-like ``(x, y, form)`` in ``text``, or None."""
    best: Optional[Tuple[int, str, float, float]] = None
    for form, pattern in _POINT_PATTERNS:
        for match in pattern.finditer(text or ""):
            try:
                x, y = float(match.group(1)), float(match.group(2))
            except (TypeError, ValueError):
                continue
            if best is None or match.end() >= best[0]:
                best = (match.end(), form, x, y)
    if best is None:
        return None
    return best[2], best[3], best[1]


def _parse_point(text: str,
                 image_size: Optional[Tuple[int, int]] = None) -> Optional[Tuple[float, float, bool, str]]:
    """Read the last point from ``text`` as ``(px, py, normalized, form)``.

    Normalized values (both <= 1.0) are multiplied by ``image_size``; pixel
    values are kept as-is. Returns None when no point is present and raises
    ValueError for a point outside the image bounds.
    """
    found = _last_point_match(text)
    if found is None:
        return None
    x, y, form = found
    normalized = x <= 1.0 and y <= 1.0
    if normalized:
        if image_size is None:
            raise ValueError("point looks normalized but the image size is unknown")
        px, py = x * image_size[0], y * image_size[1]
    else:
        px, py = x, y
    if image_size is not None:
        width, height = image_size
        if not (-_BOUNDS_TOL <= px <= width + _BOUNDS_TOL
                and -_BOUNDS_TOL <= py <= height + _BOUNDS_TOL):
            raise ValueError(
                f"Point ({px:g}, {py:g}) is outside the image bounds ({width}x{height})")
    return px, py, normalized, form


def _region_from_sample(sample: Dict[str, Any]) -> Tuple[str, Any]:
    """Ground-truth ``(box_type, region)``.

    ``region`` is a rect tuple for bboxes and a vertex list for polygons.
    Raises ValueError for a malformed annotation.
    """
    raw = sample.get("box_coordinates")
    if not isinstance(raw, (list, tuple)):
        raise ValueError("box_coordinates missing or not a list")
    try:
        coords = [float(v) for v in raw]
    except (TypeError, ValueError):
        raise ValueError(f"box_coordinates contains non-numeric values: {raw!r}")

    box_type = str(sample.get("box_type") or "").strip().lower()
    if not box_type:
        box_type = "bbox" if len(coords) == 4 else "polygon"

    if box_type == "bbox":
        if len(coords) != 4:
            raise ValueError(f"bbox needs 4 coordinates [x, y, w, h], got {len(coords)}")
        x, y, w, h = coords
        return "bbox", (x, y, x + w, y + h)
    if box_type == "polygon":
        if len(coords) == 4:
            x1, y1, x2, y2 = coords
            return "polygon", [(x1, y1), (x2, y1), (x2, y2), (x1, y2)]
        if len(coords) < 6 or len(coords) % 2:
            raise ValueError(
                f"polygon needs at least 3 (x, y) vertices, got {len(coords)} numbers")
        return "polygon", [(coords[i], coords[i + 1]) for i in range(0, len(coords), 2)]
    raise ValueError(f"unknown box_type {box_type!r}")


def _region_box(box_type: str, region: Any) -> List[float]:
    """Axis-aligned ``[x1, y1, x2, y2]`` for a region (for reporting)."""
    if box_type == "bbox":
        x1, y1, x2, y2 = region
        return [min(x1, x2), min(y1, y2), max(x1, x2), max(y1, y2)]
    xs = [v[0] for v in region]
    ys = [v[1] for v in region]
    return [min(xs), min(ys), max(xs), max(ys)]


def _point_on_segment(px: float, py: float, x1: float, y1: float,
                      x2: float, y2: float) -> bool:
    """True when (px, py) lies on the segment (used so boundaries count as inside)."""
    length = abs(x2 - x1) + abs(y2 - y1)
    cross = (x2 - x1) * (py - y1) - (y2 - y1) * (px - x1)
    if abs(cross) > _EPS * max(1.0, length):
        return False
    return (min(x1, x2) - _EPS <= px <= max(x1, x2) + _EPS
            and min(y1, y2) - _EPS <= py <= max(y1, y2) + _EPS)


def _point_in_polygon(x: float, y: float, vertices: Sequence[Tuple[float, float]]) -> bool:
    """Ray-casting point-in-polygon; a point on an edge counts as inside."""
    n = len(vertices)
    if n < 3:
        return False
    inside = False
    j = n - 1
    for i in range(n):
        xi, yi = vertices[i]
        xj, yj = vertices[j]
        if _point_on_segment(x, y, xi, yi, xj, yj):
            return True
        if (yi > y) != (yj > y):
            x_cross = (xj - xi) * (y - yi) / (yj - yi) + xi
            if x < x_cross:
                inside = not inside
        j = i
    return inside


def _point_in_region(x: float, y: float, box_type: str, region: Any) -> bool:
    if box_type == "bbox":
        x1, y1, x2, y2 = region
        x1, x2 = sorted((x1, x2))
        y1, y2 = sorted((y1, y2))
        return (x1 - _EPS <= x <= x2 + _EPS) and (y1 - _EPS <= y <= y2 + _EPS)
    return _point_in_polygon(x, y, region)


class OSWorldGBenchmark(BaseBenchmark):
    """OSWorld-G GUI grounding — click-point containment in the annotated region."""

    def load_dataset(self) -> List[Dict[str, Any]]:
        path = self._resolve_dataset(
            "osworld_g_full.json",
            mini_name="osworld_g_mini.json",
            fetch_hint="Run 'scripts/fetch_osworld_g.py' to download it.",
        )
        data = self._load_json_cached(path)
        for i, item in enumerate(data):
            item["task_id"] = str(item.get("task_id") or f"osworld_g/{i + 1}")
        return data

    async def evaluate_sample(self, sample: Dict[str, Any], params: Dict[str, Any],
                              model_name: str) -> Dict[str, Any]:
        instruction = str(
            sample.get("instruction") or sample.get("task") or "").strip()
        prompt = PROMPT_TEMPLATE.format(instruction=instruction or "(empty instruction)")

        gui_types = sample.get("gui_types") or []
        if isinstance(gui_types, str):
            gui_types = [gui_types]
        gui_types = [str(g) for g in gui_types]

        details: Dict[str, Any] = {
            "gui_types": gui_types,
            "category": gui_types[0] if gui_types else "unknown",
            "box_type": sample.get("box_type"),
            "mimo_bbox": sample.get("mimo_bbox"),
            "parsed_point": None,
        }

        # Load the screenshot once: base64 payload for the model, PNG header
        # as the image-size fallback.
        png: Optional[bytes] = None
        image_path = _find_image(str(sample.get("image_path") or ""))
        if image_path is None:
            logger.warning("OSWorld-G %s: image not found: %s",
                           sample.get("task_id", "unknown"), sample.get("image_path"))
            details["images_missing"] = True
        else:
            try:
                png = image_path.read_bytes()
            except OSError as exc:
                logger.warning("OSWorld-G %s: image unreadable: %s",
                               sample.get("task_id", "unknown"), exc)
                details["images_missing"] = True

        image_size = _sample_image_size(sample, png)
        details["image_size"] = list(image_size) if image_size else None

        images = [base64.b64encode(png).decode("utf-8")] if png is not None else None
        gen = await self._generate(prompt, params, model_name, images=images)
        answer, no_answer = answer_text(gen)

        # Ground truth first, so a bad annotation is reported as a data
        # problem rather than surfacing as a model failure.
        try:
            box_type, region = _region_from_sample(sample)
        except ValueError as exc:
            details["no_answer"] = bool(no_answer)
            return self._result(
                prompt, gen,
                correct=False,
                error_message=f"Malformed ground truth: {exc}",
                scoring_details=details,
            )
        details["box_type"] = box_type
        details["expected_box"] = [round(v, 2) for v in _region_box(box_type, region)]
        if box_type == "polygon":
            details["expected_polygon"] = [
                [round(x, 2), round(y, 2)] for x, y in region]

        if no_answer or not answer.strip():
            details["no_answer"] = True
            return self._result(
                prompt, gen,
                correct=False,
                error_message=NO_ANSWER_ERROR if no_answer else "Empty response",
                scoring_details=details,
            )

        try:
            parsed = _parse_point(answer, image_size)
        except ValueError as exc:
            details["no_answer"] = False
            return self._result(
                prompt, gen,
                correct=False,
                error_message=str(exc),
                scoring_details=details,
            )
        if parsed is None:
            details["no_answer"] = False
            return self._result(
                prompt, gen,
                correct=False,
                error_message="No point found in response (expected '(x, y)')",
                scoring_details=details,
            )

        px, py, normalized, form = parsed
        correct = _point_in_region(px, py, box_type, region)
        details.update({
            "no_answer": False,
            "parsed_point": [round(px, 2), round(py, 2)],
            "normalized": normalized,
            "point_format": form,
        })
        return self._result(
            prompt, gen,
            extracted_code=f"({px:g}, {py:g})",
            correct=correct,
            error_message=None if correct else (
                f"Point ({px:g}, {py:g}) is outside the expected {box_type} region"),
            scoring_details=details,
        )
